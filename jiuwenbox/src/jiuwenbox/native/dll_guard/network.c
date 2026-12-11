/* Domain lookups, full URLs and raw endpoints remain separate subjects.
 * A DNS approval never turns into a general permission for returned IPs. */
static int (WSAAPI *original_addrinfo)(PCSTR,PCSTR,const ADDRINFOA*,PADDRINFOA*);
static int (WSAAPI *original_addrinfow)(PCWSTR,PCWSTR,const ADDRINFOW*,PADDRINFOW*);
static int (WSAAPI *original_addrinfoexa)(PCSTR,PCSTR,DWORD,LPGUID,const ADDRINFOEXA*,PADDRINFOEXA*,PTIMEVAL,LPOVERLAPPED,LPLOOKUPSERVICE_COMPLETION_ROUTINE,LPHANDLE);
static int (WSAAPI *original_addrinfoexw)(PCWSTR,PCWSTR,DWORD,LPGUID,const ADDRINFOEXW*,PADDRINFOEXW*,PTIMEVAL,LPOVERLAPPED,LPLOOKUPSERVICE_COMPLETION_ROUTINE,LPHANDLE);
static struct hostent* (WSAAPI *original_hostbyname)(const char*);
static DNS_STATUS (WINAPI *original_dnsa)(PCSTR,WORD,DWORD,PIP4_ARRAY,PDNS_RECORD*,PVOID*);
static DNS_STATUS (WINAPI *original_dnsw)(PCWSTR,WORD,DWORD,PIP4_ARRAY,PDNS_RECORD*,PVOID*);
static DNS_STATUS (WINAPI *original_dnsutf8)(PCSTR,WORD,DWORD,PIP4_ARRAY,PDNS_RECORDA*,PVOID*);
/* MinGW's windns.h omits DnsQueryEx's request declaration. Only the stable
 * version/name prefix is inspected; the original receives the full request. */
typedef struct {ULONG version;PCWSTR name;} GuardDnsRequest;
static DNS_STATUS (WINAPI *original_dnsex)(GuardDnsRequest*,PDNS_QUERY_RESULT,PVOID);
/* Force an import dependency: dnsapi must already be loaded when DllMain
 * installs mandatory hooks, including in applications that use only Winsock. */
static void (WINAPI * volatile dns_dependency)(PVOID,DNS_FREE_TYPE)=DnsFree;
static DWORD http_application_tls=TLS_OUT_OF_INDEXES;
static volatile LONG active_http_requests;
/* Only ordinary domain queries can give this process a host-side socket
 * binding. Set this before IPC so concurrent closes cannot miss a binding. */
static volatile LONG may_have_named_sockets;
static int http_transport(void) {
    /* WinHTTP requests are authorized as URLs, not a second anonymous socket.
       Application callbacks keep their own network operation permissions. */
    if(!InterlockedCompareExchange(&active_http_requests,0,0)||TlsGetValue(http_application_tls))return 0;
    HMODULE http=GetModuleHandleW(L"winhttp.dll"),webio=GetModuleHandleW(L"webio.dll");void *frames[64];
    USHORT count=CaptureStackBackTrace(0,64,frames,NULL);
    for(USHORT i=0;i<count;i++) {
        HMODULE module=NULL;
        if(GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            (LPCWSTR)frames[i],&module)&&(module==http||(webio&&module==webio)))return 1;
    }
    return 0;
}

static int approve_domain_w(PCWSTR name,int numeric) {
    int transport=http_transport();
    if(!name || !*name) return 1; /* NULL/local-host and service-only lookups. */
    wchar_t copy[256];unsigned length=0;struct in_addr v4;struct in6_addr v6;
    while(length<256 && name[length]) {copy[length]=name[length];length++;}
    if(length>=256) return 0;
    copy[length]=0;
    /* Numeric lookups carry no domain identity; connect/send still check IP. */
    if(numeric&&(InetPtonW(AF_INET,copy,&v4)==1 || InetPtonW(AF_INET6,copy,&v6)==1)) return 1;
    if(!transport)InterlockedExchange(&may_have_named_sockets,1);
    int before=busy();guard(1);int allowed=decide(transport?36:35,copy);guard(before);return allowed;
}
static int approve_domain_a(PCSTR name,UINT encoding,int numeric) {
    if(!name || !*name) return 1;
    unsigned length=0;while(length<1024 && name[length])length++;
    if(length>=1024)return 0;
    wchar_t wide[256];int count=MultiByteToWideChar(encoding,MB_ERR_INVALID_CHARS,name,length,wide,255);
    if(!count)return 0;wide[count]=0;return approve_domain_w(wide,numeric);
}
static int WSAAPI hook_addrinfo(PCSTR name,PCSTR service,const ADDRINFOA *hints,PADDRINFOA *out) {
    if(!busy()&&!approve_domain_a(name,CP_ACP,1)) {if(out)*out=NULL;WSASetLastError(WSAEACCES);return WSAEACCES;}
    return original_addrinfo(name,service,hints,out);
}
static int WSAAPI hook_addrinfow(PCWSTR name,PCWSTR service,const ADDRINFOW *hints,PADDRINFOW *out) {
    if(!busy()&&!approve_domain_w(name,1)) {if(out)*out=NULL;WSASetLastError(WSAEACCES);return WSAEACCES;}
    return original_addrinfow(name,service,hints,out);
}
static int WSAAPI hook_addrinfoexa(PCSTR name,PCSTR service,DWORD ns,LPGUID id,const ADDRINFOEXA *hints,PADDRINFOEXA *out,
                                  PTIMEVAL timeout,LPOVERLAPPED ov,LPLOOKUPSERVICE_COMPLETION_ROUTINE cb,LPHANDLE cancel) {
    if(!busy()&&!approve_domain_a(name,CP_ACP,1)) {
        if(out)*out=NULL;if(cancel)*cancel=NULL;WSASetLastError(WSAEACCES);return WSAEACCES;
    }
    return original_addrinfoexa(name,service,ns,id,hints,out,timeout,ov,cb,cancel);
}
static int WSAAPI hook_addrinfoexw(PCWSTR name,PCWSTR service,DWORD ns,LPGUID id,const ADDRINFOEXW *hints,PADDRINFOEXW *out,
                                  PTIMEVAL timeout,LPOVERLAPPED ov,LPLOOKUPSERVICE_COMPLETION_ROUTINE cb,LPHANDLE cancel) {
    if(!busy()&&!approve_domain_w(name,1)) {
        if(out)*out=NULL;if(cancel)*cancel=NULL;WSASetLastError(WSAEACCES);return WSAEACCES;
    }
    return original_addrinfoexw(name,service,ns,id,hints,out,timeout,ov,cb,cancel);
}
static struct hostent* WSAAPI hook_hostbyname(const char *name) {
    if(!busy()&&!approve_domain_a(name,CP_ACP,1)){WSASetLastError(WSAEACCES);return NULL;}
    return original_hostbyname(name);
}
static DNS_STATUS WINAPI hook_dnsa(PCSTR name,WORD type,DWORD flags,PIP4_ARRAY servers,PDNS_RECORD *out,PVOID *reserved) {
    if(!busy()&&!approve_domain_a(name,CP_ACP,0)){if(out)*out=NULL;return ERROR_ACCESS_DENIED;}
    return original_dnsa(name,type,flags,servers,out,reserved);
}
static DNS_STATUS WINAPI hook_dnsw(PCWSTR name,WORD type,DWORD flags,PIP4_ARRAY servers,PDNS_RECORD *out,PVOID *reserved) {
    if(!busy()&&!approve_domain_w(name,0)){if(out)*out=NULL;return ERROR_ACCESS_DENIED;}
    return original_dnsw(name,type,flags,servers,out,reserved);
}
static DNS_STATUS WINAPI hook_dnsutf8(PCSTR name,WORD type,DWORD flags,PIP4_ARRAY servers,PDNS_RECORDA *out,PVOID *reserved) {
    if(!busy()&&!approve_domain_a(name,CP_UTF8,0)){if(out)*out=NULL;return ERROR_ACCESS_DENIED;}
    return original_dnsutf8(name,type,flags,servers,out,reserved);
}
static DNS_STATUS WINAPI hook_dnsex(GuardDnsRequest *request,PDNS_QUERY_RESULT out,PVOID cancel) {
    if(!busy()&&request) {
        if(request->version<1||request->version>3)return ERROR_NOT_SUPPORTED;
        if(!approve_domain_w(request->name,0)) {
            if(out){out->QueryStatus=ERROR_ACCESS_DENIED;out->pQueryRecords=NULL;}
            return ERROR_ACCESS_DENIED;
        }
    }
    return original_dnsex(request,out,cancel);
}
static int (WSAAPI *original_connect)(SOCKET,const struct sockaddr*,int);
static int (WSAAPI *original_bind)(SOCKET,const struct sockaddr*,int);
static SOCKET (WSAAPI *original_accept)(SOCKET,struct sockaddr*,int*);
static int (WSAAPI *original_wsaconnect)(SOCKET,const struct sockaddr*,int,LPWSABUF,LPWSABUF,LPQOS,LPQOS);
static int (WSAAPI *original_sendto)(SOCKET,const char*,int,int,const struct sockaddr*,int);
static int (WSAAPI *original_wsasendto)(SOCKET,LPWSABUF,DWORD,LPDWORD,DWORD,const struct sockaddr*,int,LPWSAOVERLAPPED,LPWSAOVERLAPPED_COMPLETION_ROUTINE);
static int (WSAAPI *original_send)(SOCKET,const char*,int,int);
static int (WSAAPI *original_wsasend)(SOCKET,LPWSABUF,DWORD,LPDWORD,DWORD,LPWSAOVERLAPPED,LPWSAOVERLAPPED_COMPLETION_ROUTINE);
static int (WSAAPI *original_closesocket)(SOCKET);
static int (WSAAPI *original_ioctl)(SOCKET,DWORD,LPVOID,DWORD,LPVOID,DWORD,LPDWORD,LPWSAOVERLAPPED,LPWSAOVERLAPPED_COMPLETION_ROUTINE);
static LPFN_CONNECTEX original_connectex;

/* Winsock-based wakeups (including curl's threaded resolver) pair sockets
 * inside one process. Admit only an exclusive, ephemeral listener bound by
 * this thread. Once connected, require both ends of the exact pair before
 * sending anything. Regular loopback services still use endpoint policy. */
typedef struct WakeupPair {
    SOCKET listener,client,peer;
    USHORT port;
    DWORD thread;
    struct WakeupPair *next;
} WakeupPair;
static WakeupPair *wakeup_pairs;
static SRWLOCK wakeup_lock=SRWLOCK_INIT;

static int is_loopback_v4(const struct sockaddr *address,int length) {
    return address && length>=sizeof(struct sockaddr_in) && address->sa_family==AF_INET &&
        ((const struct sockaddr_in*)address)->sin_addr.s_addr==htonl(INADDR_LOOPBACK);
}
static USHORT local_port(SOCKET s,int remote) {
    struct sockaddr_in address;
    int length=sizeof(address);
    int status=remote?getpeername(s,(struct sockaddr*)&address,&length):
        getsockname(s,(struct sockaddr*)&address,&length);
    return !status&&is_loopback_v4((struct sockaddr*)&address,length)?address.sin_port:0;
}
static int socket_option(SOCKET s,int option) {
    int value=0,length=sizeof(value);
    return !getsockopt(s,SOL_SOCKET,option,(char*)&value,&length)?value:0;
}
static int paired_connections(SOCKET client,SOCKET peer,USHORT port) {
    USHORT source=local_port(client,0);
    return source && local_port(client,1)==port && local_port(peer,0)==port && local_port(peer,1)==source;
}

static int WSAAPI hook_bind(SOCKET s,const struct sockaddr *address,int length) {
    int status=original_bind(s,address,length);
    if(status||busy()||!is_loopback_v4(address,length)||((const struct sockaddr_in*)address)->sin_port||
        !socket_option(s,SO_EXCLUSIVEADDRUSE)||socket_option(s,SO_TYPE)!=SOCK_STREAM)return status;
    USHORT port=local_port(s,0);
    if(!port)return status;
    WakeupPair *pair=HeapAlloc(GetProcessHeap(),0,sizeof(*pair));
    if(!pair)return status;
    *pair=(WakeupPair){s,INVALID_SOCKET,INVALID_SOCKET,port,GetCurrentThreadId(),NULL};
    AcquireSRWLockExclusive(&wakeup_lock);
    pair->next=wakeup_pairs;
    wakeup_pairs=pair;
    ReleaseSRWLockExclusive(&wakeup_lock);
    return status;
}

static int connect_wakeup(SOCKET s,const struct sockaddr *address,int length,int *status) {
    if(!is_loopback_v4(address,length)||socket_option(s,SO_TYPE)!=SOCK_STREAM)return 0;
    USHORT port=((const struct sockaddr_in*)address)->sin_port;
    DWORD thread=GetCurrentThreadId();
    int handled=0,error=0;
    AcquireSRWLockExclusive(&wakeup_lock);
    for(WakeupPair *pair=wakeup_pairs;pair;pair=pair->next) {
        if(pair->listener==INVALID_SOCKET||pair->thread!=thread||pair->port!=port||
            pair->client!=INVALID_SOCKET||local_port(pair->listener,0)!=port||
            !socket_option(pair->listener,SO_EXCLUSIVEADDRUSE)||!socket_option(pair->listener,SO_ACCEPTCONN))continue;
        /* closesocket takes this lock, so the listener cannot be recycled during connect. */
        guard(1);
        *status=original_connect(s,address,length);
        error=WSAGetLastError();
        guard(0);
        if(!*status)pair->client=s;
        handled=1;
        break;
    }
    ReleaseSRWLockExclusive(&wakeup_lock);
    if(handled&&*status)WSASetLastError(error);
    return handled;
}

static SOCKET WSAAPI hook_accept(SOCKET listener,struct sockaddr *address,int *length) {
    SOCKET peer=original_accept(listener,address,length);
    if(peer==INVALID_SOCKET||busy())return peer;
    AcquireSRWLockExclusive(&wakeup_lock);
    for(WakeupPair *pair=wakeup_pairs;pair;pair=pair->next) {
        if(pair->listener!=listener||pair->client==INVALID_SOCKET||pair->peer!=INVALID_SOCKET)continue;
        if(paired_connections(pair->client,peer,pair->port))pair->peer=peer;
        break;
    }
    ReleaseSRWLockExclusive(&wakeup_lock);
    return peer;
}

static int send_to_wakeup_peer(SOCKET s) {
    int matched=0;
    AcquireSRWLockShared(&wakeup_lock);
    for(WakeupPair *pair=wakeup_pairs;pair;pair=pair->next) {
        if(pair->peer!=INVALID_SOCKET&&(pair->client==s||pair->peer==s)) {
            matched=paired_connections(pair->client,pair->peer,pair->port);
            break;
        }
    }
    ReleaseSRWLockShared(&wakeup_lock);
    return matched;
}

/* Keep undecided request bytes in the process. Only the calling socket owns
 * the prefix; the table lock is never held over a policy check or network I/O. */
#define PROXY_LINE_SIZE 8192
typedef struct ProxyPrefix {
    SOCKET socket;
    unsigned length, flushed;
    int writing;
    char text[PROXY_LINE_SIZE];
    struct ProxyPrefix *next;
} ProxyPrefix;
static ProxyPrefix *proxy_prefixes;
static SRWLOCK proxy_lock=SRWLOCK_INIT;

static ProxyPrefix **proxy_slot(SOCKET socket) {
    ProxyPrefix **slot=&proxy_prefixes;
    while(*slot && (*slot)->socket!=socket)slot=&(*slot)->next;
    return slot;
}
static void proxy_remove(ProxyPrefix **slot) {
    ProxyPrefix *entry=*slot;
    *slot=entry->next;
    HeapFree(GetProcessHeap(),0,entry);
}
/* A failed second connect must not discard bytes already accepted on a stream.
 * A disconnected Winsock socket may legitimately be reused (DisconnectEx). */
static int proxy_before_connect(SOCKET socket) {
    AcquireSRWLockExclusive(&proxy_lock);
    ProxyPrefix **slot=proxy_slot(socket);
    int error=0;
    if(*slot) {
        SOCKADDR_STORAGE peer;
        int size=sizeof(peer);
        if((*slot)->writing)error=WSAEWOULDBLOCK;
        else if(!getpeername(socket,(struct sockaddr*)&peer,&size))error=WSAEISCONN;
        else if(WSAGetLastError()==WSAENOTCONN)proxy_remove(slot);
        else error=WSAGetLastError();
    }
    ReleaseSRWLockExclusive(&proxy_lock);
    if(error)WSASetLastError(error);
    return !error;
}

typedef enum {PROXY_PASS, PROXY_MORE, PROXY_URL, PROXY_INVALID} ProxyAction;
static ProxyAction proxy_target(char *line,unsigned length,wchar_t *url) {
    static const char *methods[]={"CONNECT ","GET ","HEAD ","POST ","PUT ","DELETE ","OPTIONS ","PATCH ","TRACE "};
    if(!length)return PROXY_PASS;
    unsigned start=0;
    int connect=0;
    for(unsigned i=0;i<sizeof(methods)/sizeof(*methods);i++) {
        unsigned n=(unsigned)lstrlenA(methods[i]);
        if(length<n && !memcmp(line,methods[i],length))return PROXY_MORE;
        if(length>=n && !memcmp(line,methods[i],n)){start=n;connect=i==0;break;}
    }
    if(!start)return PROXY_PASS;
    char *target=line+start;
    unsigned available=length-start;
    /* Release origin-form requests and other protocols as soon as unambiguous. */
    if(!connect && _strnicmp(target,"http://",min(available,7)) &&
                   _strnicmp(target,"https://",min(available,8)))return PROXY_PASS;
    char *end=memchr(target,' ',available);
    if(!end)return length==PROXY_LINE_SIZE ? PROXY_INVALID : PROXY_MORE;
    int bytes=(int)(end-target);
    if(!bytes || memchr(target,0,bytes))return PROXY_INVALID;
    unsigned prefix=connect?8:0;
    if(connect)lstrcpyW(url,L"https://");
    int n=MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,target,bytes,url+prefix,4095-prefix-connect);
    if(!n)return PROXY_INVALID;
    if(connect)url[prefix+n++]=L'/';
    url[prefix+n]=0;
    return PROXY_URL;
}

typedef struct {
    ProxyPrefix *entry;
    DWORD held; /* Bytes accepted locally from this invocation. */
} ProxyWrite;

/* Returns a Winsock error or zero. A nonzero held count suppresses the native
 * write. An incomplete overlapped write cannot be acknowledged with a fake
 * completion; leave it untouched so the caller can supply a complete target. */
static int proxy_prepare(SOCKET socket,const WSABUF *parts,DWORD count,int can_hold,ProxyWrite *write) {
    if(http_transport() || socket_option(socket,SO_TYPE)!=SOCK_STREAM)return 0;
    wchar_t url[4096];
    char line[PROXY_LINE_SIZE];
    AcquireSRWLockExclusive(&proxy_lock);
    ProxyPrefix **slot=proxy_slot(socket);
    ProxyPrefix *entry=*slot;
    if(entry && entry->writing) {
        ReleaseSRWLockExclusive(&proxy_lock);
        return WSAEWOULDBLOCK;
    }
    unsigned previous=entry?entry->length:0, length=previous;
    if(previous)CopyMemory(line,entry->text,previous);
    for(DWORD i=0;i<count && length<sizeof(line);i++) {
        unsigned take=min(parts[i].len,sizeof(line)-length);
        if(take){CopyMemory(line+length,parts[i].buf,take);length+=take;}
    }
    if(length==previous) {
        ReleaseSRWLockExclusive(&proxy_lock);
        return 0;
    }
    ProxyAction action=proxy_target(line,length,url);
    int error=0;
    if(action==PROXY_MORE) {
        if(!can_hold)error=WSAEOPNOTSUPP;
        else {
            if(!entry) {
                entry=HeapAlloc(GetProcessHeap(),HEAP_ZERO_MEMORY,sizeof(*entry));
                if(entry){entry->socket=socket;*slot=entry;}
            }
            if(!entry)error=WSAENOBUFS;
            else {
                write->held=length-previous;
                CopyMemory(entry->text+previous,line+previous,write->held);
                entry->length=length;
            }
        }
    }
    if(entry && !error){entry->writing=1;write->entry=entry;}
    ReleaseSRWLockExclusive(&proxy_lock);
    if(action==PROXY_INVALID || (action==PROXY_URL && !decide(32,url)))return WSAEACCES;
    return error;
}
static void proxy_finish(ProxyWrite *write,int keep) {
    if(!write->entry)return;
    AcquireSRWLockExclusive(&proxy_lock);
    if(keep)write->entry->writing=0;
    else proxy_remove(proxy_slot(write->entry->socket));
    ReleaseSRWLockExclusive(&proxy_lock);
}
static int proxy_flush(ProxyPrefix *entry) {
    while(entry && entry->flushed<entry->length) {
        int n=original_send(entry->socket,entry->text+entry->flushed,entry->length-entry->flushed,0);
        if(n==SOCKET_ERROR)return WSAGetLastError();
        if(!n)return WSAECONNRESET;
        entry->flushed+=n;
    }
    return 0;
}

static int approve_endpoint(SOCKET socket,const struct sockaddr *address,int length,int connecting) {
    int transport=http_transport();
    wchar_t ip[64],endpoint[96]; unsigned port=0; int type=0,size=sizeof(type);
    if(!address || getsockopt(socket,SOL_SOCKET,SO_TYPE,(char*)&type,&size)) return 0;
    if(address->sa_family==AF_INET && length>=sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *v=(const struct sockaddr_in*)address;
        if(!InetNtopW(AF_INET,(void*)&v->sin_addr,ip,64)) return 0;
        port=ntohs(v->sin_port); wsprintfW(endpoint,L"%s:%u",ip,port);
    } else if(address->sa_family==AF_INET6 && length>=sizeof(struct sockaddr_in6)) {
        const struct sockaddr_in6 *v=(const struct sockaddr_in6*)address;
        if(!InetNtopW(AF_INET6,(void*)&v->sin6_addr,ip,64)) return 0;
        port=ntohs(v->sin6_port);
        if(v->sin6_scope_id)wsprintfW(endpoint,L"[%s%%%u]:%u",ip,v->sin6_scope_id,port);
        else wsprintfW(endpoint,L"[%s]:%u",ip,port);
    } else return 0;
    if(!port)return 0;
    if(transport)return decide(type==SOCK_DGRAM?38:37,endpoint);
    wchar_t id[32];
    _ui64tow_s((unsigned long long)socket,id,32,10);
    DWORD action=connecting?80:82;
    return decide_pair(action+(type==SOCK_DGRAM),endpoint,id);
}
static int approve_peer(SOCKET socket) {
    struct sockaddr_storage address; int length=sizeof(address);
    return !getpeername(socket,(struct sockaddr*)&address,&length)&&approve_endpoint(socket,(struct sockaddr*)&address,length,0);
}
static int WSAAPI hook_connect(SOCKET s,const struct sockaddr *a,int n) {
    if(busy()) return original_connect(s,a,n);
    if(!proxy_before_connect(s))return SOCKET_ERROR;
    int status;
    if(connect_wakeup(s,a,n,&status))return status;
    guard(1); int allowed=approve_endpoint(s,a,n,1); guard(0);
    if(!allowed) {WSASetLastError(WSAEACCES); return SOCKET_ERROR;}
    return original_connect(s,a,n);
}
static int WSAAPI hook_wsaconnect(SOCKET s,const struct sockaddr *a,int n,LPWSABUF x,LPWSABUF y,LPQOS q,LPQOS g) {
    if(busy()) return original_wsaconnect(s,a,n,x,y,q,g);
    if(!proxy_before_connect(s))return SOCKET_ERROR;
    guard(1); int allowed=approve_endpoint(s,a,n,1); guard(0);
    if(!allowed) {WSASetLastError(WSAEACCES); return SOCKET_ERROR;}
    return original_wsaconnect(s,a,n,x,y,q,g);
}
static BOOL PASCAL hook_connectex(SOCKET s,const struct sockaddr *a,int n,PVOID b,DWORD l,LPDWORD sent,LPOVERLAPPED ov) {
    if(!original_connectex) {WSASetLastError(WSAEACCES); return FALSE;}
    if(busy()) return original_connectex(s,a,n,b,l,sent,ov);
    if(!proxy_before_connect(s))return FALSE;
    WSABUF initial={l,(char*)b};
    ProxyWrite write={0};
    guard(1);
    int error=approve_endpoint(s,a,n,1)?0:WSAEACCES;
    if(!error && l)error=b?proxy_prepare(s,&initial,1,0,&write):WSAEFAULT;
    guard(0);
    proxy_finish(&write,0);
    if(error) {WSASetLastError(error); return FALSE;}
    return original_connectex(s,a,n,b,l,sent,ov);
}
static int WSAAPI hook_ioctl(SOCKET s,DWORD code,LPVOID in,DWORD ni,LPVOID out,DWORD no,LPDWORD got,LPWSAOVERLAPPED ov,LPWSAOVERLAPPED_COMPLETION_ROUTINE cb) {
    int result=original_ioctl(s,code,in,ni,out,no,got,ov,cb);
    GUID target=WSAID_CONNECTEX;
    if(code==SIO_GET_EXTENSION_FUNCTION_POINTER && ni==sizeof(GUID) && in && !memcmp(in,&target,sizeof(target))) {
        if(result || !out || no<sizeof(LPFN_CONNECTEX) || ov) {WSASetLastError(WSAEOPNOTSUPP); return SOCKET_ERROR;}
        LPFN_CONNECTEX found=*(LPFN_CONNECTEX*)out;
        if(original_connectex && found!=original_connectex) {WSASetLastError(WSAEOPNOTSUPP); return SOCKET_ERROR;}
        original_connectex=found; *(LPFN_CONNECTEX*)out=hook_connectex;
    }
    return result;
}
#include "behavior_network.c"

typedef enum {WRITE_SEND, WRITE_SENDTO, WRITE_WSASEND, WRITE_WSASENDTO} WriteApi;
typedef struct {
    WriteApi api;
    SOCKET socket;
    LPWSABUF parts;
    DWORD count, flags;
    LPDWORD sent;
    const struct sockaddr *address;
    int address_length;
    LPWSAOVERLAPPED overlapped;
    LPWSAOVERLAPPED_COMPLETION_ROUTINE completion;
} SocketWrite;

static int native_write(const SocketWrite *w) {
    switch(w->api) {
    case WRITE_SEND:
        return original_send(w->socket,w->parts->buf,(int)w->parts->len,w->flags);
    case WRITE_SENDTO:
        return original_sendto(w->socket,w->parts->buf,(int)w->parts->len,w->flags,w->address,w->address_length);
    case WRITE_WSASEND:
        return original_wsasend(w->socket,w->parts,w->count,w->sent,w->flags,w->overlapped,w->completion);
    default:
        return original_wsasendto(w->socket,w->parts,w->count,w->sent,w->flags,w->address,w->address_length,w->overlapped,w->completion);
    }
}
static int guarded_write(const SocketWrite *w) {
    int vector=w->api==WRITE_WSASEND || w->api==WRITE_WSASENDTO;
    int connected=w->api==WRITE_SEND || w->api==WRITE_WSASEND;
    if(busy() || (connected && send_to_wakeup_peer(w->socket)))return native_write(w);
    if(!w->parts || (vector && !w->overlapped && !w->sent)) {
        WSASetLastError(WSAEFAULT);
        return SOCKET_ERROR;
    }
    for(DWORD i=0;i<w->count;i++) {
        if(w->parts[i].len && !w->parts[i].buf){WSASetLastError(WSAEFAULT);return SOCKET_ERROR;}
    }
    if(!vector && (int)w->parts->len<0){WSASetLastError(WSAEINVAL);return SOCKET_ERROR;}

    ProxyWrite proxy={0};
    guard(1);
    int allowed=w->address?approve_endpoint(w->socket,w->address,w->address_length,0):approve_peer(w->socket);
    int can_hold=!w->overlapped && !w->completion && !w->flags;
    int error=allowed?proxy_prepare(w->socket,w->parts,w->count,can_hold,&proxy):WSAEACCES;
    if(!error && !socket_buffers_event(w->socket,w->parts,w->count,w->address,w->address_length))error=WSAEACCES;
    guard(0);
    if(error) {
        /* The caller may have queued further pieces after an acknowledged
         * prefix. Once that request is denied, this stream cannot resume at
         * a known request boundary. A new connection starts with empty state. */
        if(proxy.entry && error==WSAEACCES)shutdown(w->socket,SD_SEND);
        proxy_finish(&proxy,0);
        WSASetLastError(error);
        return SOCKET_ERROR;
    }
    if(proxy.held) {
        if(w->sent)*w->sent=proxy.held;
        proxy_finish(&proxy,1);
        return vector?0:(int)proxy.held;
    }

    /* Only prior calls were acknowledged locally. Replay those bytes first;
     * native counts/completions for this call then refer to its buffers alone. */
    error=proxy_flush(proxy.entry);
    int result=error?SOCKET_ERROR:native_write(w);
    if(result==SOCKET_ERROR && !error)error=WSAGetLastError();
    proxy_finish(&proxy,error && error!=WSA_IO_PENDING);
    if(result==SOCKET_ERROR)WSASetLastError(error);
    return result;
}

static int WSAAPI hook_sendto(SOCKET s,const char *b,int n,int f,const struct sockaddr *a,int l) {
    WSABUF part={(DWORD)n,(char*)b};
    SocketWrite w={WRITE_SENDTO,s,&part,1,(DWORD)f,NULL,a,l};
    return guarded_write(&w);
}
static int WSAAPI hook_wsasendto(SOCKET s,LPWSABUF b,DWORD n,LPDWORD sent,DWORD f,const struct sockaddr *a,int l,LPWSAOVERLAPPED ov,LPWSAOVERLAPPED_COMPLETION_ROUTINE cb) {
    SocketWrite w={WRITE_WSASENDTO,s,b,n,f,sent,a,l,ov,cb};
    return guarded_write(&w);
}
static int WSAAPI hook_send(SOCKET s,const char *b,int n,int f) {
    WSABUF part={(DWORD)n,(char*)b};
    SocketWrite w={WRITE_SEND,s,&part,1,(DWORD)f};
    return guarded_write(&w);
}
static int WSAAPI hook_wsasend(SOCKET s,LPWSABUF b,DWORD n,LPDWORD sent,DWORD f,LPWSAOVERLAPPED ov,LPWSAOVERLAPPED_COMPLETION_ROUTINE cb) {
    SocketWrite w={WRITE_WSASEND,s,b,n,f,sent,NULL,0,ov,cb};
    return guarded_write(&w);
}
static void forget_wakeup_socket(SOCKET s) {
    AcquireSRWLockExclusive(&wakeup_lock);
    WakeupPair **next=&wakeup_pairs;
    while(*next) {
        WakeupPair *pair=*next;
        if(pair->client==s||pair->peer==s||(pair->listener==s&&pair->peer==INVALID_SOCKET)) {
            *next=pair->next;
            HeapFree(GetProcessHeap(),0,pair);
        } else {
            if(pair->listener==s)pair->listener=INVALID_SOCKET;
            next=&pair->next;
        }
    }
    ReleaseSRWLockExclusive(&wakeup_lock);
}
static int WSAAPI hook_closesocket(SOCKET s) {
    ProxyWrite write={0};
    AcquireSRWLockExclusive(&proxy_lock);
    write.entry=*proxy_slot(s);
    if(write.entry && write.entry->writing) {
        ReleaseSRWLockExclusive(&proxy_lock);
        WSASetLastError(WSAEWOULDBLOCK);
        return SOCKET_ERROR;
    }
    if(write.entry)write.entry->writing=1;
    ReleaseSRWLockExclusive(&proxy_lock);
    if(!busy()){
        forget_wakeup_socket(s);
        if (InterlockedCompareExchange(&may_have_named_sockets, 0, 0)) {
            wchar_t id[32];
            _ui64tow_s((unsigned long long)s, id, 32, 10);
            guard(1);
            decide(84, id);
            guard(0);
        }
    }
    int result=original_closesocket(s);
    int error=result?WSAGetLastError():0;
    proxy_finish(&write,result!=0);
    if(error)WSASetLastError(error);
    return result;
}

typedef struct HttpEntry {HINTERNET handle; WINHTTP_STATUS_CALLBACK callback; DWORD flags; int cancelled,authorized; struct HttpEntry *next;} HttpEntry;
static HttpEntry *http_entries;
static SRWLOCK http_lock=SRWLOCK_INIT;
static HINTERNET (WINAPI *original_httpopen)(LPCWSTR,DWORD,LPCWSTR,LPCWSTR,DWORD);
static HINTERNET (WINAPI *original_httpconnect)(HINTERNET,LPCWSTR,INTERNET_PORT,DWORD);
static HINTERNET (WINAPI *original_httprequest)(HINTERNET,LPCWSTR,LPCWSTR,LPCWSTR,LPCWSTR,LPCWSTR*,DWORD);
static BOOL (WINAPI *original_httpsend)(HINTERNET,LPCWSTR,DWORD,LPVOID,DWORD,DWORD,DWORD_PTR);
static BOOL (WINAPI *original_httpclose)(HINTERNET);
static WINHTTP_STATUS_CALLBACK (WINAPI *original_httpcallback)(HINTERNET,WINHTTP_STATUS_CALLBACK,DWORD,DWORD_PTR);
static int http_lookup(HINTERNET handle,HttpEntry *out) {
    int found=0; AcquireSRWLockShared(&http_lock);
    for(HttpEntry *p=http_entries;p;p=p->next) if(p->handle==handle) {*out=*p;found=1;break;}
    ReleaseSRWLockShared(&http_lock); return found;
}
static int http_remember(HttpEntry *entry) {
    int ok=0; AcquireSRWLockExclusive(&http_lock);
    HttpEntry *p=http_entries; for(;p;p=p->next) if(p->handle==entry->handle) break;
    if(!p) {p=HeapAlloc(GetProcessHeap(),HEAP_ZERO_MEMORY,sizeof(*p)); if(p){p->next=http_entries;http_entries=p;}}
    if(p){HttpEntry *next=p->next;int delta=entry->authorized-p->authorized;
        *p=*entry;p->next=next;if(delta)InterlockedExchangeAdd(&active_http_requests,delta);ok=1;}
    ReleaseSRWLockExclusive(&http_lock); return ok;
}
static void http_forget(HINTERNET handle) {
    AcquireSRWLockExclusive(&http_lock); HttpEntry **p=&http_entries;
    while(*p){if((*p)->handle==handle){HttpEntry *old=*p;*p=old->next;
        if(old->authorized)InterlockedDecrement(&active_http_requests);HeapFree(GetProcessHeap(),0,old);break;}p=&(*p)->next;}
    ReleaseSRWLockExclusive(&http_lock);
}
static void CALLBACK http_status(HINTERNET h,DWORD_PTR context,DWORD status,LPVOID info,DWORD length) {
    HttpEntry item; if(!http_lookup(h,&item)) return;
    int before=busy(); guard(1);
    if(status==WINHTTP_CALLBACK_STATUS_REDIRECT) {
        /* REDIRECT reports UTF-16 characters, unlike most WinHTTP statuses. */
        wchar_t target[4096]; DWORD chars=length;
        int allowed=info && chars>0 && chars<4096;
        if(allowed){CopyMemory(target,info,chars*sizeof(wchar_t));target[chars]=0;allowed=decide(32,target);}
        if(!allowed){item.cancelled=1;http_remember(&item);original_httpclose(h);}
    }
    if(status==WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING) http_forget(h);
    /* Application callbacks never inherit our recursion bypass. */
    guard(0);
    void *application_before=TlsGetValue(http_application_tls);
    TlsSetValue(http_application_tls,(void*)1);
    if(item.callback && (item.flags&status)) item.callback(h,context,status,info,length);
    TlsSetValue(http_application_tls,application_before);
    guard(before);
}
static int http_track(HINTERNET handle,HINTERNET parent) {
    HttpEntry item={0}; if(parent) http_lookup(parent,&item); item.handle=handle; item.cancelled=0;item.authorized=0;
    if(!http_remember(&item)) return 0;
    return original_httpcallback(handle,http_status,item.flags|WINHTTP_CALLBACK_FLAG_REDIRECT|WINHTTP_CALLBACK_FLAG_HANDLES,0)!=WINHTTP_INVALID_STATUS_CALLBACK;
}
static HINTERNET WINAPI hook_httpopen(LPCWSTR agent,DWORD access,LPCWSTR proxy,LPCWSTR bypass,DWORD flags) {
    HINTERNET handle=original_httpopen(agent,access,proxy,bypass,flags);
    if(handle&&!http_track(handle,NULL)){original_httpclose(handle);http_forget(handle);return NULL;}return handle;
}
static HINTERNET WINAPI hook_httpconnect(HINTERNET parent,LPCWSTR host,INTERNET_PORT port,DWORD reserved) {
    HINTERNET handle=original_httpconnect(parent,host,port,reserved);
    if(handle&&!http_track(handle,parent)){original_httpclose(handle);http_forget(handle);return NULL;}return handle;
}
static HINTERNET WINAPI hook_httprequest(HINTERNET parent,LPCWSTR verb,LPCWSTR path,LPCWSTR version,LPCWSTR referer,LPCWSTR *types,DWORD flags) {
    HINTERNET handle=original_httprequest(parent,verb,path,version,referer,types,flags);
    if(handle&&!http_track(handle,parent)){original_httpclose(handle);http_forget(handle);return NULL;}return handle;
}
static WINHTTP_STATUS_CALLBACK WINAPI hook_httpcallback(HINTERNET h,WINHTTP_STATUS_CALLBACK callback,DWORD flags,DWORD_PTR reserved) {
    HttpEntry item;if(!http_lookup(h,&item))return original_httpcallback(h,callback,flags,reserved);
    WINHTTP_STATUS_CALLBACK previous=item.callback;
    if(original_httpcallback(h,http_status,flags|WINHTTP_CALLBACK_FLAG_REDIRECT|WINHTTP_CALLBACK_FLAG_HANDLES,reserved)==WINHTTP_INVALID_STATUS_CALLBACK) return WINHTTP_INVALID_STATUS_CALLBACK;
    item.callback=callback;item.flags=flags;http_remember(&item);return previous;
}
static BOOL WINAPI hook_httpsend(HINTERNET h,LPCWSTR headers,DWORD nh,LPVOID data,DWORD nd,DWORD total,DWORD_PTR context) {
    HttpEntry item={0};wchar_t url[4096];DWORD size=sizeof(url);
    int before=busy();guard(1);
    int allowed=(!http_lookup(h,&item)||!item.cancelled)&&WinHttpQueryOption(h,WINHTTP_OPTION_URL,url,&size)
        &&http_body_event(h,68,data,nd);
    if(allowed&&item.handle){item.authorized=1;allowed=http_remember(&item);}
    BOOL result=FALSE;if(allowed)result=original_httpsend(h,headers,nh,data,nd,total,context);
    DWORD error=GetLastError();guard(before);if(!allowed)error=ERROR_ACCESS_DENIED;SetLastError(error);return result;
}
static BOOL WINAPI hook_httpclose(HINTERNET h) {
    HttpEntry item;if(http_lookup(h,&item)&&item.cancelled){http_forget(h);return TRUE;}
    return original_httpclose(h);
}
static int install_network_hooks(void) {
    if(!dns_dependency)return 1;
    http_application_tls=TlsAlloc();if(http_application_tls==TLS_OUT_OF_INDEXES)return 1;
    int status=0;
#define NETWORK_HOOK(api,hook,original) if(!status) status=MH_CreateHook(api,hook,(void**)&original)
    NETWORK_HOOK(getaddrinfo,hook_addrinfo,original_addrinfo);
    NETWORK_HOOK(GetAddrInfoW,hook_addrinfow,original_addrinfow);
    NETWORK_HOOK(GetAddrInfoExA,hook_addrinfoexa,original_addrinfoexa);
    NETWORK_HOOK(GetAddrInfoExW,hook_addrinfoexw,original_addrinfoexw);
    NETWORK_HOOK(gethostbyname,hook_hostbyname,original_hostbyname);
    /* windns.h declares these without dllimport: hook the actual exports,
     * not this module's linker-generated import thunks. */
    NETWORK_HOOK(GetProcAddress(GetModuleHandleW(L"dnsapi.dll"),"DnsQuery_A"),hook_dnsa,original_dnsa);
    NETWORK_HOOK(GetProcAddress(GetModuleHandleW(L"dnsapi.dll"),"DnsQuery_W"),hook_dnsw,original_dnsw);
    NETWORK_HOOK(GetProcAddress(GetModuleHandleW(L"dnsapi.dll"),"DnsQuery_UTF8"),hook_dnsutf8,original_dnsutf8);
    NETWORK_HOOK(GetProcAddress(GetModuleHandleW(L"dnsapi.dll"),"DnsQueryEx"),hook_dnsex,original_dnsex);
    NETWORK_HOOK(bind,hook_bind,original_bind);
    NETWORK_HOOK(accept,hook_accept,original_accept);
    NETWORK_HOOK(connect,hook_connect,original_connect);
    NETWORK_HOOK(WSAConnect,hook_wsaconnect,original_wsaconnect);
    NETWORK_HOOK(WSAIoctl,hook_ioctl,original_ioctl);
    NETWORK_HOOK(sendto,hook_sendto,original_sendto);
    NETWORK_HOOK(WSASendTo,hook_wsasendto,original_wsasendto);
    NETWORK_HOOK(send,hook_send,original_send);
    NETWORK_HOOK(WSASend,hook_wsasend,original_wsasend);
    NETWORK_HOOK(recv,hook_recv,original_recv);
    NETWORK_HOOK(WSARecv,hook_wsarecv,original_wsarecv);
    NETWORK_HOOK(closesocket,hook_closesocket,original_closesocket);
    NETWORK_HOOK(WinHttpOpen,hook_httpopen,original_httpopen);
    NETWORK_HOOK(WinHttpConnect,hook_httpconnect,original_httpconnect);
    NETWORK_HOOK(WinHttpOpenRequest,hook_httprequest,original_httprequest);
    NETWORK_HOOK(WinHttpSendRequest,hook_httpsend,original_httpsend);
    NETWORK_HOOK(WinHttpSetStatusCallback,hook_httpcallback,original_httpcallback);
    NETWORK_HOOK(WinHttpCloseHandle,hook_httpclose,original_httpclose);
#undef NETWORK_HOOK
    return status;
}
