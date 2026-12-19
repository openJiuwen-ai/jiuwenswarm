/* CP5 operations. Wire actions 64..69 are independent from access-open flags.
 * The broker authenticates the actor from the named-pipe connection. */
typedef NTSTATUS (NTAPI *IoFn)(HANDLE,HANDLE,PVOID,PVOID,PIO_STATUS_BLOCK,PVOID,ULONG,PLARGE_INTEGER,PULONG);
static IoFn original_readfile,original_writefile;
static BOOL (WINAPI *original_terminate)(HANDLE,UINT);
static NTSTATUS (NTAPI *original_ntterminate)(HANDLE,NTSTATUS);
static BOOL (WINAPI *original_httpread)(HINTERNET,LPVOID,DWORD,LPDWORD);
static BOOL (WINAPI *original_httpwrite)(HINTERNET,LPCVOID,DWORD,LPDWORD);

static int file_event(HANDLE file,DWORD operation) {
    wchar_t path[32768];DWORD size=GetFinalPathNameByHandleW(file,path,32768,0);
    if(config.magic!=0x44474334&&GetFileType(file)==FILE_TYPE_DISK) {
        /* Strict Guard still needs a disk verdict when the DOS path is unavailable. */
        if(!size||size>=32768)size=GetFinalPathNameByHandleW(file,path,32768,VOLUME_NAME_NT);
        return size&&size<32768&&decide(operation,path);
    }
    /* Pipes/console/device I/O are not file events. */
    return !size||size>=32768||runtime_device(path)||decide(operation,path);
}
static int file_write_event(HANDLE file,DWORD operation,PVOID buffer,ULONG size,PLARGE_INTEGER offset) {
    wchar_t path[32768],metadata[8192];
    DWORD path_size=GetFinalPathNameByHandleW(file,path,32768,0);
    if(!path_size||path_size>=32768)return file_event(file,operation);
    if(!policy_probe_name(path))return decide(operation,path);
    LONGLONG position=-1;
    int valid=size<=4096&&(!size||buffer);
    if(valid&&!offset) {
        /* A relative write is eligible only when its current position is zero.
           Querying with a zero distance does not move the file pointer. */
        LARGE_INTEGER zero={0},current={0};
        if(!SetFilePointerEx(file,zero,&current,FILE_CURRENT))valid=0;
        else position=current.QuadPart;
    }
    __try {
        if(valid&&offset)position=offset->QuadPart;
        if(valid) {
            char content[4097];
            for(ULONG index=0;index<size;index++) {
                content[index]=((char*)buffer)[index];
                if(content[index]==0)valid=0;
            }
            content[size]=0;
            if(valid)wsprintfW(metadata,L"write:%lu:%I64d:%hs",size,position,content);
        }
    } __except(EXCEPTION_EXECUTE_HANDLER) {
        valid=0;
    }
    if(!valid)wcscpy_s(metadata,_countof(metadata),L"invalid");
    return decide_pair(71,path,metadata);
}
static NTSTATUS NTAPI hook_readfile(HANDLE f,HANDLE e,PVOID apc,PVOID context,PIO_STATUS_BLOCK io,
                                   PVOID buffer,ULONG size,PLARGE_INTEGER offset,PULONG key) {
    if(busy())return original_readfile(f,e,apc,context,io,buffer,size,offset,key);
    guard(1);int allowed=file_event(f,64);guard(0);
    if(!allowed)return denied(NULL,io);
    return original_readfile(f,e,apc,context,io,buffer,size,offset,key);
}
static NTSTATUS NTAPI hook_writefile(HANDLE f,HANDLE e,PVOID apc,PVOID context,PIO_STATUS_BLOCK io,
                                    PVOID buffer,ULONG size,PLARGE_INTEGER offset,PULONG key) {
    if(busy())return original_writefile(f,e,apc,context,io,buffer,size,offset,key);
    guard(1);int allowed=file_write_event(f,65,buffer,size,offset);guard(0);
    if(!allowed)return denied(NULL,io);
    return original_writefile(f,e,apc,context,io,buffer,size,offset,key);
}
static BOOL WINAPI hook_terminate(HANDLE process,UINT code) {
    if(busy())return original_terminate(process,code);
    DWORD pid=GetProcessId(process);wchar_t target[24];
    if(!pid)return original_terminate(process,code);
    wsprintfW(target,L"%lu",pid);
    guard(1);int allowed=decide(69,target);
    BOOL result=allowed?original_terminate(process,code):FALSE;
    DWORD error=GetLastError();guard(0);SetLastError(allowed?error:ERROR_ACCESS_DENIED);
    return result;
}
static NTSTATUS NTAPI hook_ntterminate(HANDLE process,NTSTATUS code) {
    if(busy())return original_ntterminate(process,code);
    DWORD pid=GetProcessId(process);wchar_t target[24];
    /* RtlExitUserProcess uses NtTerminateProcess for normal self-exit, also
     * while holding process/loader locks. Never request approval here.
     * Explicit TerminateProcess calls are handled by the Win32 hook above. */
    if(!pid||pid==GetCurrentProcessId())return original_ntterminate(process,code);
    wsprintfW(target,L"%lu",pid);
    guard(1);int allowed=decide(69,target);
    NTSTATUS result=allowed?original_ntterminate(process,code):(NTSTATUS)0xc0000022L;
    guard(0);return result;
}
static int http_body_event(HINTERNET h,DWORD operation,LPCVOID data,DWORD bytes) {
    wchar_t url[4096],body[8193];DWORD length=sizeof(url);
    if(!WinHttpQueryOption(h,WINHTTP_OPTION_URL,url,&length))return 1;
    if(operation==67)return decide(67,url);
    if(bytes>8192)bytes=8192;
    int count=data&&bytes?MultiByteToWideChar(CP_UTF8,0,data,bytes,body,8192):0;
    body[count]=0;
    return decide_pair(68,url,body);
}
static BOOL WINAPI hook_httpread(HINTERNET h,LPVOID data,DWORD bytes,LPDWORD read) {
    if(busy())return original_httpread(h,data,bytes,read);
    guard(1);int allowed=http_body_event(h,67,NULL,0);
    BOOL ok=allowed?original_httpread(h,data,bytes,read):FALSE;
    DWORD error=GetLastError();guard(0);SetLastError(allowed?error:ERROR_ACCESS_DENIED);return ok;
}
static BOOL WINAPI hook_httpwrite(HINTERNET h,LPCVOID data,DWORD bytes,LPDWORD written) {
    if(busy())return original_httpwrite(h,data,bytes,written);
    guard(1);int allowed=http_body_event(h,68,data,bytes);
    BOOL ok=allowed?original_httpwrite(h,data,bytes,written):FALSE;
    DWORD error=GetLastError();guard(0);SetLastError(allowed?error:ERROR_ACCESS_DENIED);return ok;
}
static int install_behavior_hooks(void) {
    HMODULE nt=GetModuleHandleW(L"ntdll.dll"),kernel=GetModuleHandleW(L"kernelbase.dll");
    int status=MH_CreateHook(GetProcAddress(nt,"NtReadFile"),hook_readfile,(void**)&original_readfile);
    if(!status)status=MH_CreateHook(GetProcAddress(nt,"NtWriteFile"),hook_writefile,(void**)&original_writefile);
    if(!status)status=MH_CreateHook(GetProcAddress(kernel,"TerminateProcess"),hook_terminate,(void**)&original_terminate);
    if(!status)status=MH_CreateHook(GetProcAddress(nt,"NtTerminateProcess"),hook_ntterminate,(void**)&original_ntterminate);
    if(!status)status=MH_CreateHook(WinHttpReadData,hook_httpread,(void**)&original_httpread);
    if(!status)status=MH_CreateHook(WinHttpWriteData,hook_httpwrite,(void**)&original_httpwrite);
    return status;
}
