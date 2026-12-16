/* Socket fallback: an endpoint URI is truthful when the HTTP URL is opaque.
 * TLS records/binary payloads are not treated as plaintext content. WinHTTP
 * has its separate plaintext hooks and is excluded here to prevent duplicates. */
static int (WSAAPI *original_recv)(SOCKET,char*,int,int);
static int (WSAAPI *original_wsarecv)(SOCKET,LPWSABUF,DWORD,LPDWORD,LPDWORD,LPWSAOVERLAPPED,LPWSAOVERLAPPED_COMPLETION_ROUTINE);
static int socket_event(SOCKET socket,DWORD operation,const char *data,DWORD length,const struct sockaddr *address,int address_size) {
    if(http_transport()||send_to_wakeup_peer(socket))return 1;
    SOCKADDR_STORAGE peer;int size=sizeof(peer);
    if(!address) {
        if(getpeername(socket,(struct sockaddr*)&peer,&size))return 1;
        address=(struct sockaddr*)&peer;address_size=size;
    }
    wchar_t host[NI_MAXHOST],port[NI_MAXSERV],url[NI_MAXHOST+64],body[8193];
    if(GetNameInfoW(address,address_size,host,NI_MAXHOST,port,NI_MAXSERV,NI_NUMERICHOST|NI_NUMERICSERV))return 1;
    int type=SOCK_STREAM;size=sizeof(type);getsockopt(socket,SOL_SOCKET,SO_TYPE,(char*)&type,&size);
    wsprintfW(url,address->sa_family==AF_INET6?L"%s://[%s]:%s":L"%s://%s:%s",type==SOCK_DGRAM?L"udp":L"tcp",host,port);
    wchar_t id[32];
    _ui64tow_s((unsigned long long)socket,id,32,10);
    if(operation==67)return decide_pair(85,url,id);
    if(length>8192)length=8192;
    /* TLS content types 20..23 and non-text bytes cannot be content-regex input. */
    int textual=data&&length&&!(length>2&&(unsigned char)data[0]>=20&&(unsigned char)data[0]<=23&&data[1]==3);
    for(DWORD i=0;textual&&i<length;i++)if((unsigned char)data[i]<32&&data[i]!='\r'&&data[i]!='\n'&&data[i]!='\t')textual=0;
    int count=textual?MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,data,length,body,8192):0;
    body[count]=0;
    LPCWSTR fields[]={url,id,body};
    return decide_fields(86,fields,3);
}
static int socket_buffers_event(SOCKET socket,LPWSABUF buffers,DWORD count,const struct sockaddr *address,int size) {
    char prefix[8192];DWORD used=0;
    for(DWORD i=0;i<count&&used<sizeof(prefix);i++) {
        DWORD take=buffers[i].len;if(take>sizeof(prefix)-used)take=sizeof(prefix)-used;
        if(take&&buffers[i].buf){CopyMemory(prefix+used,buffers[i].buf,take);used+=take;}
    }
    return socket_event(socket,68,prefix,used,address,size);
}
static int WSAAPI hook_recv(SOCKET s,char *buffer,int size,int flags) {
    if(busy())return original_recv(s,buffer,size,flags);
    guard(1);int allowed=socket_event(s,67,NULL,0,NULL,0);guard(0);
    if(!allowed){WSASetLastError(WSAEACCES);return SOCKET_ERROR;}
    return original_recv(s,buffer,size,flags);
}
static int WSAAPI hook_wsarecv(SOCKET s,LPWSABUF buffers,DWORD count,LPDWORD read,LPDWORD flags,
                             LPWSAOVERLAPPED overlapped,LPWSAOVERLAPPED_COMPLETION_ROUTINE completion) {
    if(busy())return original_wsarecv(s,buffers,count,read,flags,overlapped,completion);
    guard(1);int allowed=socket_event(s,67,NULL,0,NULL,0);guard(0);
    if(!allowed){WSASetLastError(WSAEACCES);return SOCKET_ERROR;}
    return original_wsarecv(s,buffers,count,read,flags,overlapped,completion);
}
