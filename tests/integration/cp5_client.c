/* Real CP5 side effects against temporary files and a loopback HTTP server. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <winhttp.h>
#include <stdio.h>

static int wakeup_pair(void) {
    WSADATA data;
    if(WSAStartup(MAKEWORD(2,2),&data))return 20;
    SOCKET listener=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP),client=INVALID_SOCKET,peer=INVALID_SOCKET;
    int result=21,exclusive=1;
    struct sockaddr_in address={0};address.sin_family=AF_INET;address.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    int size=sizeof(address);
    if(setsockopt(listener,SOL_SOCKET,SO_EXCLUSIVEADDRUSE,(char*)&exclusive,sizeof(exclusive))||
       bind(listener,(struct sockaddr*)&address,sizeof(address))||listen(listener,1)||
       getsockname(listener,(struct sockaddr*)&address,&size))goto done;
    client=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
    if(connect(client,(struct sockaddr*)&address,sizeof(address)))goto done;
    peer=accept(listener,NULL,NULL);
    if(peer==INVALID_SOCKET)goto done;
    char byte=0;
    if(send(client,"a",1,0)!=1||recv(peer,&byte,1,0)!=1||byte!='a')goto done;
    DWORD count=0,flags=0;WSABUF output={1,"b"},input={1,&byte};
    if(WSASend(peer,&output,1,&count,0,NULL,NULL)||count!=1||
       WSARecv(client,&input,1,&count,&flags,NULL,NULL)||count!=1||byte!='b')goto done;
    result=0;
done:
    if(peer!=INVALID_SOCKET)closesocket(peer);
    if(client!=INVALID_SOCKET)closesocket(client);
    if(listener!=INVALID_SOCKET)closesocket(listener);
    WSACleanup();return result;
}

int wmain(int argc,wchar_t **argv) {
    if(argc==3&&!wcscmp(argv[1],L"--load")){
        HMODULE module=LoadLibraryW(argv[2]);
        if(!module)return 50;
        FreeLibrary(module);return 0;
    }
    if(argc==2&&!wcscmp(argv[1],L"--wakeup"))return wakeup_pair();
    if(argc==2){if(wcscmp(argv[1],L"--exit"))Sleep(10000);return 0;}
    if(argc!=5)return 2;
    HANDLE file=CreateFileW(argv[1],GENERIC_READ,FILE_SHARE_READ,NULL,OPEN_EXISTING,0,NULL);
    if(file==INVALID_HANDLE_VALUE)return 3;
    char bytes[8];DWORD got;
    for(int i=0;i<3;i++)if(!ReadFile(file,bytes,1,&got,NULL)){CloseHandle(file);return 4;}
    CloseHandle(file);
    file=CreateFileW(argv[2],GENERIC_WRITE,FILE_SHARE_READ,NULL,CREATE_ALWAYS,0,NULL);
    if(file==INVALID_HANDLE_VALUE)return 5;
    if(!WriteFile(file,"TEST",4,&got,NULL)){CloseHandle(file);return 6;}
    CloseHandle(file);
    if(!DeleteFileW(argv[2]))return 7;
    HINTERNET session=WinHttpOpen(L"CP5-test",WINHTTP_ACCESS_TYPE_NO_PROXY,NULL,NULL,0);
    HINTERNET connection=WinHttpConnect(session,L"127.0.0.1",(INTERNET_PORT)_wtoi(argv[3]),0);
    HINTERNET request=WinHttpOpenRequest(connection,L"POST",L"/cp5",NULL,NULL,NULL,0);
    char body[]="TEST_PRIVATE";
    BOOL ok=WinHttpSendRequest(request,NULL,0,body,sizeof(body)-1,sizeof(body)-1,0)
        &&WinHttpReceiveResponse(request,NULL)&&WinHttpReadData(request,bytes,sizeof(bytes),&got);
    WinHttpCloseHandle(request);WinHttpCloseHandle(connection);WinHttpCloseHandle(session);
    if(!ok)return 8;
    wchar_t command[32768];wsprintfW(command,L"\"%s\" --wait",argv[0]);
    STARTUPINFOW startup={sizeof(startup)};PROCESS_INFORMATION child={0};
    if(!CreateProcessW(argv[0],command,NULL,NULL,FALSE,CREATE_NO_WINDOW,NULL,NULL,&startup,&child))return 9;
    printf("ACTOR=%lu TARGET=%lu\n",GetCurrentProcessId(),child.dwProcessId);fflush(stdout);
    ok=TerminateProcess(child.hProcess,0);
    CloseHandle(child.hProcess);CloseHandle(child.hThread);
    return ok?0:10;
}
