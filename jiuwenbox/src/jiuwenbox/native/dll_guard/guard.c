/* Windows x64 file, process and network runtime Guard.
 * Supported APIs and user-mode isolation limits are documented in README.md. */
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0603
#endif
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <mswsock.h>
#include <windows.h>
#include <winternl.h>
#include <winhttp.h>
#include <windns.h>
#include <stdlib.h>
#include "MinHook.h"

typedef NTSTATUS(NTAPI *CreateFn)(PHANDLE,ACCESS_MASK,POBJECT_ATTRIBUTES,PIO_STATUS_BLOCK,PLARGE_INTEGER,ULONG,ULONG,ULONG,ULONG,PVOID,ULONG);
typedef NTSTATUS(NTAPI *OpenFn)(PHANDLE,ACCESS_MASK,POBJECT_ATTRIBUTES,PIO_STATUS_BLOCK,ULONG,ULONG);
typedef BOOL(WINAPI *ProcFn)(HANDLE,LPCWSTR,LPWSTR,LPSECURITY_ATTRIBUTES,LPSECURITY_ATTRIBUTES,BOOL,DWORD,LPVOID,LPCWSTR,LPSTARTUPINFOW,LPPROCESS_INFORMATION,PHANDLE);
static CreateFn original_create;
static OpenFn original_open;
static ProcFn original_process;
typedef NTSTATUS(NTAPI *QueryObjectFn)(HANDLE,ULONG,PVOID,ULONG,PULONG);
typedef NTSTATUS(NTAPI *QueryAttributesFn)(POBJECT_ATTRIBUTES,PVOID);
typedef NTSTATUS(NTAPI *QueryProcessFn)(HANDLE,ULONG,PVOID,ULONG,PULONG);
static QueryObjectFn query_object;
static QueryAttributesFn query_attributes;
static QueryProcessFn query_process;
static DWORD tls_slot;
static wchar_t self_path[1024];
static LONG sequence;
static struct Config {DWORD magic; wchar_t pipe[256],ready[256];} config;
#define GUARD_MAX_REQUEST_BYTES (128u * 1024u)

static int busy(void) { return TlsGetValue(tls_slot)!=NULL; }
static void guard(int on) { TlsSetValue(tls_slot,(void*)(ULONG_PTR)on); }
static int transfer(HANDLE pipe, void *data, DWORD size, int writing) {
    char *cursor=(char*)data;
    while(size) {
        DWORD count=0;
        BOOL ok=writing?WriteFile(pipe,cursor,size,&count,NULL):ReadFile(pipe,cursor,size,&count,NULL);
        if(!ok || !count) return 0;
        size-=count; cursor+=count;
    }
    return 1;
}
static int decide_fields(DWORD action,LPCWSTR *fields,int count) {
    struct Request {DWORD magic,pid,seq,action,length;} request;
    struct Reply {DWORD magic,seq,allowed;} reply;
    /* A Windows command line can contain 32767 UTF-16 code units. UTF-8
       serialization plus exe/cwd must not turn a valid launch into DENY. */
    char local_text[8192]; DWORD total=0,offset=0;
    if(count<1||count>3)return 0;
    for(int i=0;i<count;i++) {
        int size=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,fields[i],-1,NULL,0,NULL,NULL);
        if(!size||(DWORD)size>GUARD_MAX_REQUEST_BYTES-total)return 0;
        total+=size;
    }
    char *text=total<=sizeof(local_text)?local_text:HeapAlloc(GetProcessHeap(),0,total);
    if(!text)return 0;
    HANDLE pipe=INVALID_HANDLE_VALUE;int allowed=config.magic==0x44474334,ok=0;
    for(int i=0;i<count;i++) {
        int size=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,fields[i],-1,text+offset,total-offset,NULL,NULL);
        if(!size)goto cleanup;
        offset+=size;
    }
    request.magic=0x44475231; request.pid=GetCurrentProcessId(); request.seq=InterlockedIncrement(&sequence);
    request.action=action; request.length=total-1;
    pipe=CreateFileW(config.pipe,GENERIC_READ|GENERIC_WRITE,0,NULL,OPEN_EXISTING,0,NULL);
    if(pipe==INVALID_HANDLE_VALUE)goto cleanup;
    ok=transfer(pipe,&request,sizeof(request),1)&&transfer(pipe,text,request.length,1)&&transfer(pipe,&reply,sizeof(reply),0);
    if(ok && reply.magic==0x44475031 && reply.seq==request.seq)allowed=reply.allowed==1;
cleanup:
    if(!ok && config.magic==0x44474334)OutputDebugStringW(L"CP5 broker unavailable; operation continues without collection\n");
    if(pipe!=INVALID_HANDLE_VALUE)CloseHandle(pipe);
    if(text!=local_text)HeapFree(GetProcessHeap(),0,text);
    return allowed;
}
static int decide(DWORD action,LPCWSTR resource) {return decide_fields(action,&resource,1);}
__declspec(dllexport) int WINAPI jiuwen_runtime_guard_decide(DWORD action,LPCWSTR resource) {
    return decide(action,resource);
}
static int decide_pair(DWORD action,LPCWSTR first,LPCWSTR second) {
    LPCWSTR fields[2]={first,second}; return decide_fields(action,fields,2);
}
static int http_body_event(HINTERNET h,DWORD operation,LPCVOID data,DWORD bytes);
static int object_path(POBJECT_ATTRIBUTES attrs,wchar_t *out,DWORD capacity) {
    if(!attrs) return 0;
    UNICODE_STRING empty={0};UNICODE_STRING *object_name=attrs->ObjectName?attrs->ObjectName:&empty;
    if(!object_name->Buffer&&object_name->Length)return 0;
    DWORD size=object_name->Length/sizeof(wchar_t),prefix=0;
    if(size>=capacity||(!size&&!attrs->RootDirectory)) return 0;
    if(attrs->RootDirectory && (!size||object_name->Buffer[0]!=L'\\')) {
        prefix=GetFinalPathNameByHandleW(attrs->RootDirectory,out,capacity,0);
        if(!prefix) {
            /* Pipe-directory handles have no Win32 final file name. Obtain
               their kernel object name without trusting caller-supplied cwd. */
            BYTE data[8192];ULONG used=0;
            if(query_object(attrs->RootDirectory,1,data,sizeof(data),&used)<0)return 0;
            UNICODE_STRING *name=(UNICODE_STRING*)data;
            prefix=name->Length/sizeof(wchar_t);
            if(!name->Buffer||prefix>=capacity)return 0;
            CopyMemory(out,name->Buffer,name->Length);out[prefix]=0;
        }
        if(!prefix||prefix+size+2>capacity) return 0;
        if(size&&out[prefix-1]!=L'\\')out[prefix++]=L'\\';
    }
    if(prefix+size>=capacity) return 0;
    if(size)CopyMemory(out+prefix,object_name->Buffer,size*sizeof(wchar_t));
    out[prefix+size]=0;
    return 1;
}
static int directory_object(POBJECT_ATTRIBUTES attrs,ULONG options) {
    if(options&1)return 1; /* FILE_DIRECTORY_FILE */
    if(options&0x40)return 0; /* FILE_NON_DIRECTORY_FILE */
    /* Call the metadata API directly: a directory handle need not have been
       opened with FILE_DIRECTORY_FILE (e.g. Bash chdir / backup semantics). */
    struct {LARGE_INTEGER times[4];ULONG attributes;} info;
    return query_attributes(attrs,&info)>=0&&(info.attributes&FILE_ATTRIBUTE_DIRECTORY);
}
static DWORD action(ACCESS_MASK access,ULONG disposition,ULONG options,int directory) {
    DWORD mask=0;
    if(access&(GENERIC_READ|GENERIC_ALL|FILE_READ_DATA|FILE_READ_ATTRIBUTES|FILE_READ_EA)) mask|=1;
    if((access&(GENERIC_WRITE|GENERIC_ALL|FILE_WRITE_DATA|FILE_APPEND_DATA|FILE_WRITE_ATTRIBUTES|FILE_WRITE_EA|WRITE_DAC|WRITE_OWNER))
       || disposition!=1) mask|=2;
    if((access&(DELETE|GENERIC_ALL)) || (directory&&(access&FILE_DELETE_CHILD)) || (options&0x1000)) mask|=8;
    /* FILE_TRAVERSE shares the FILE_EXECUTE bit. Traversing a directory is
       a read operation, not execution of code inside the protected root. */
    if(access&(GENERIC_EXECUTE|GENERIC_ALL|FILE_EXECUTE)) mask|=directory?1:4;
    return mask?mask:1;
}
static NTSTATUS denied(PHANDLE handle,PIO_STATUS_BLOCK io) {
    NTSTATUS status=(NTSTATUS)0xc0000022L;
    if(handle) *handle=NULL;
    if(io) { io->Status=status; io->Information=0; }
    return status;
}
static int runtime_device(LPCWSTR path) {
    /* FileGuard governs filesystem resources. IPC and kernel devices retain
       their OS behavior; network operations use the network hooks below. */
    if(!_wcsnicmp(path,L"\\??\\GLOBALROOT\\",15))return runtime_device(path+14);
    if(!_wcsnicmp(path,L"\\Device\\",8))
        return _wcsnicmp(path,L"\\Device\\HarddiskVolume",22)
            &&_wcsnicmp(path,L"\\Device\\Mup\\",12)
            &&_wcsnicmp(path,L"\\Device\\LanmanRedirector\\",25);
    if(!_wcsnicmp(path,L"\\??\\",4)) {
        const wchar_t *name=path+4;
        if(((name[0]>=L'A'&&name[0]<=L'Z')||(name[0]>=L'a'&&name[0]<=L'z'))&&name[1]==L':')
            return name[2]!=L'\\';
        if(!_wcsnicmp(name,L"UNC\\",4))return 0;
        if(!_wcsnicmp(name,L"Volume{",7)&&wcschr(name,L'\\'))return 0;
        return 1;
    }
    return 0;
}
static int policy_probe_char(wchar_t value) {
    return (value>=L'a'&&value<=L'z')||(value>=L'0'&&value<=L'5');
}
static int policy_probe_name(LPCWSTR path) {
    static const wchar_t prefix[]=L"__PSScriptPolicyTest_";
    if(!path)return 0;
    LPCWSTR name=path;
    for(LPCWSTR cursor=path;*cursor;cursor++)if(*cursor==L'\\'||*cursor==L'/')name=cursor+1;
    if(_wcsnicmp(name,prefix,21))return 0;
    name+=21;
    for(int index=0;index<8;index++)if(!policy_probe_char(name[index]))return 0;
    if(name[8]!=L'.'||!policy_probe_char(name[9])||!policy_probe_char(name[10])||
       !policy_probe_char(name[11])||name[12]!=L'.')return 0;
    return !_wcsicmp(name+13,L"ps1")||!_wcsicmp(name+13,L"psm1");
}
#ifdef GUARD_DIAGNOSTICS
static void trace_status(LPCWSTR api,LPCWSTR path,NTSTATUS status,ACCESS_MASK access) {
    if(status!=(NTSTATUS)0xc0000022L)return;
    wchar_t line[2400];char encoded[7200];DWORD count;
    wsprintfW(line,L"GUARD %s path=%s status=%08lx access=%08lx\n",api,path,status,access);
    int length=WideCharToMultiByte(CP_UTF8,0,line,-1,encoded,sizeof(encoded),NULL,NULL);
    if(length>1)WriteFile(GetStdHandle(STD_ERROR_HANDLE),encoded,length-1,&count,NULL);
}
#else
#define trace_status(api,path,status,access) ((void)0)
#endif
static int softdelete_decision_delegated(void);
static NTSTATUS NTAPI hook_create(PHANDLE h,ACCESS_MASK a,POBJECT_ATTRIBUTES o,PIO_STATUS_BLOCK io,
                                 PLARGE_INTEGER z,ULONG at,ULONG sh,ULONG disp,ULONG op,PVOID ea,ULONG el) {
    if(busy()) return original_create(h,a,o,io,z,at,sh,disp,op,ea,el);
    guard(1);
    wchar_t path[2048]=L"<unresolved>";
    int resolved=object_path(o,path,2048),allowed=resolved,probe_create=0;
    if(allowed&&!runtime_device(path)) {
        /* Creation/truncation and delete-on-close can mutate without a later
           NtWriteFile/DeleteFile call. Each is a separate single-target event. */
        DWORD mask=action(a,disp,op,directory_object(o,op));
        if(disp!=1) {
            if(policy_probe_name(path)&&(mask&2)&&!(mask&~3)) {
                wchar_t metadata[64];
                /* The create decision covers this exact read/write mask. Other
                   access types keep the ordinary creation and access checks. */
                wsprintfW(metadata,L"create:%lu:%lu",disp,mask);
                allowed=decide_pair(70,path,metadata);
                probe_create=allowed;
            } else {
                allowed=decide(65,path);
            }
        }
        if(allowed&&(op&0x1000)&&!softdelete_decision_delegated())allowed=decide(66,path);
        if(allowed&&!probe_create)allowed=decide(mask,path);
    }
    NTSTATUS status=!allowed?
        denied(h,io):original_create(h,a,o,io,z,at,sh,disp,op,ea,el);
    trace_status(L"create",path,status,a);guard(0); return status;
}
static NTSTATUS NTAPI hook_open(PHANDLE h,ACCESS_MASK a,POBJECT_ATTRIBUTES o,PIO_STATUS_BLOCK io,ULONG sh,ULONG op) {
    if(busy()) return original_open(h,a,o,io,sh,op);
    /* Reopening an already held anonymous pipe is not a new filesystem or
       named IPC destination. Such handles intentionally have no object name. */
    if(o&&o->RootDirectory&&(!o->ObjectName||!o->ObjectName->Length)
       &&GetFileType(o->RootDirectory)==FILE_TYPE_PIPE)return original_open(h,a,o,io,sh,op);
    guard(1);
    wchar_t path[2048]=L"<unresolved>";
    int resolved=object_path(o,path,2048);
#ifdef GUARD_DIAGNOSTICS
    if(!resolved&&o){wchar_t name[512]={0};if(o->ObjectName&&o->ObjectName->Buffer&&o->ObjectName->Length<1024)CopyMemory(name,o->ObjectName->Buffer,o->ObjectName->Length);
        wsprintfW(path,L"<unresolved root=%p length=%u name=%s type=%lu>",o->RootDirectory,o->ObjectName?o->ObjectName->Length:0,name,GetFileType(o->RootDirectory));}
#endif
    NTSTATUS status=(!resolved||(!runtime_device(path)&&!decide(action(a,1,op,directory_object(o,op)),path)))?
        denied(h,io):original_open(h,a,o,io,sh,op);
    trace_status(L"open",path,status,a);guard(0); return status;
}

typedef NTSTATUS(NTAPI *SetInfoFn)(HANDLE,PIO_STATUS_BLOCK,PVOID,ULONG,FILE_INFORMATION_CLASS);
typedef NTSTATUS(NTAPI *DeleteFn)(POBJECT_ATTRIBUTES);
static SetInfoFn original_setinfo;
static DeleteFn original_delete;
static BOOL (WINAPI *original_deletefile)(LPCWSTR);
static BOOL (WINAPI *original_removedir)(LPCWSTR);
static BOOL (WINAPI *original_movefileex)(LPCWSTR,LPCWSTR,DWORD);

static BOOL WINAPI hook_movefileex(LPCWSTR source,LPCWSTR target,DWORD flags) {
    if(busy()||!source||!target||!*source||!*target||(flags&MOVEFILE_DELAY_UNTIL_REBOOT))
        return original_movefileex(source,target,flags);
    /* A normal rename opens the source with DELETE before NtSetInformationFile
       sees the target. Approve the pair first so both native checks can use the
       same execution receipt. Keep those checks enabled during the real call. */
    wchar_t source_path[2048],target_path[2048];
    guard(1);
    DWORD source_size=GetFullPathNameW(source,2048,source_path,NULL);
    DWORD target_size=GetFullPathNameW(target,2048,target_path,NULL);
    int allowed=source_size&&source_size<2048&&target_size&&target_size<2048
        &&decide_pair(16,source_path,target_path);
    guard(0);
    if(!allowed) {
        SetLastError(ERROR_ACCESS_DENIED);
        return FALSE;
    }
    return original_movefileex(source,target,flags);
}

static int softdelete_decision_delegated(void) {
    HMODULE module=GetModuleHandleW(L"jiuwen_softdelete.dll");
    return module&&GetProcAddress(module,"jiuwen_softdelete_decision_available")!=NULL;
}
static BOOL checked_delete(LPCWSTR path,BOOL (WINAPI *original)(LPCWSTR)) {
    if(busy()) return original(path);
    guard(1);wchar_t absolute[2048];
    DWORD size=path?GetFullPathNameW(path,2048,absolute,NULL):0;
    int allowed=size>0&&size<2048&&(softdelete_decision_delegated()||decide(66,absolute));
    BOOL result=allowed?original(path):FALSE;
    DWORD error=allowed?GetLastError():ERROR_ACCESS_DENIED;
    guard(0);SetLastError(error);return result;
}
static BOOL WINAPI hook_deletefile(LPCWSTR path){return checked_delete(path,original_deletefile);}
static BOOL WINAPI hook_removedir(LPCWSTR path){return checked_delete(path,original_removedir);}
static NTSTATUS NTAPI hook_delete(POBJECT_ATTRIBUTES attrs) {
    if(busy()) return original_delete(attrs);
    guard(1); wchar_t path[2048];
    NTSTATUS status=object_path(attrs,path,2048)&&(softdelete_decision_delegated()||decide(66,path))?original_delete(attrs):(NTSTATUS)0xc0000022L;
    guard(0); return status;
}
static NTSTATUS NTAPI hook_setinfo(HANDLE file,PIO_STATUS_BLOCK io,PVOID data,ULONG size,FILE_INFORMATION_CLASS kind) {
    if(busy()) return original_setinfo(file,io,data,size,kind);
    if(GetFileType(file)==FILE_TYPE_PIPE) return original_setinfo(file,io,data,size,kind);
    /* Rename/link: base and Ex variants. Disposition, EOF and allocation all
       mutate the existing file; approve before invoking the original syscall. */
    int pair=kind==10||kind==11||kind==65||kind==72;
    int write=pair||kind==13||kind==64||kind==19||kind==20||kind==4;
    if(!write) return original_setinfo(file,io,data,size,kind);
    guard(1); wchar_t source[2048],target[2048];
    DWORD length=GetFinalPathNameByHandleW(file,source,2048,0);
    int allowed=length>0&&length<2048;
    if(allowed&&pair) {
        if(!data||size<20) allowed=0;
        else {
            HANDLE root=*(HANDLE*)((BYTE*)data+8);
            ULONG bytes=*(ULONG*)((BYTE*)data+16);
            if(bytes>size-20||bytes>4094||bytes%2) allowed=0;
            else {
                UNICODE_STRING name={.Length=(USHORT)bytes,.MaximumLength=(USHORT)bytes,.Buffer=(PWSTR)((BYTE*)data+20)};
                OBJECT_ATTRIBUTES attrs={.Length=sizeof(attrs),.RootDirectory=root,.ObjectName=&name};
                allowed=object_path(&attrs,target,2048);
                if(allowed&&(kind==10||kind==65))allowed=decide(66,source);
                if(allowed)allowed=decide(65,target);
                if(allowed)allowed=decide_pair((kind==10||kind==65)?16:17,source,target);
            }
        }
    } else if(allowed) {
        if((kind==13||kind==64)?!softdelete_decision_delegated():1) allowed=decide((kind==13||kind==64)?66:65,source);
    }
    NTSTATUS status=allowed?original_setinfo(file,io,data,size,kind):denied(NULL,io);
    guard(0); return status;
}

/* Import-table injection for descendants is compiled from child_injection.c. */
#include "child_injection.c"
#include "network.c"

#include "behavior.c"

static BOOL WINAPI hook_process(HANDLE tok,LPCWSTR app,LPWSTR cmd,LPSECURITY_ATTRIBUTES pa,
    LPSECURITY_ATTRIBUTES ta,BOOL inh,DWORD flags,LPVOID env,LPCWSTR cwd,LPSTARTUPINFOW si,
    LPPROCESS_INFORMATION pi,PHANDLE nt) {
    if(busy()) return original_process(tok,app,cmd,pa,ta,inh,flags,env,cwd,si,pi,nt);
    guard(1);
    BOOL ok=original_process(tok,app,cmd,pa,ta,inh,flags|CREATE_SUSPENDED,env,cwd,si,pi,nt);
    if(ok && pi) {
        wchar_t executable[2048],directory[2048]; DWORD length=2048;
        int ready=QueryFullProcessImageNameW(pi->hProcess,0,executable,&length)&&length<2048;
        if(cwd) {if(lstrlenW(cwd)>=2048) ready=0; else lstrcpyW(directory,cwd);}
        else {DWORD size=GetCurrentDirectoryW(2048,directory); if(!size||size>=2048) ready=0;}
        LPCWSTR fields[3]={executable,cmd?cmd:executable,directory};
        int allowed=ready&&decide_fields(40,fields,3);
        if(allowed) {
            if(config.magic==0x44474334 && child_skip_behavior(executable)) {
                OutputDebugStringW(L"CP5 child injection excluded; suspended child was terminated\n");
                allowed=0;
            } else if(inject_import_child(pi->hProcess)!=1) {
                if(config.magic==0x44474334)
                    OutputDebugStringW(L"CP5 child injection failed; suspended child was terminated\n");
                allowed=0;
            }
        }
        if(!allowed) {
            TerminateProcess(pi->hProcess,125);
            CloseHandle(pi->hThread); CloseHandle(pi->hProcess);
            ZeroMemory(pi,sizeof(*pi)); SetLastError(ERROR_ACCESS_DENIED); ok=FALSE;
        } else if(!(flags&CREATE_SUSPENDED) && ResumeThread(pi->hThread)==(DWORD)-1) {
            TerminateProcess(pi->hProcess,125);
            CloseHandle(pi->hThread); CloseHandle(pi->hProcess);
            ZeroMemory(pi,sizeof(*pi)); SetLastError(ERROR_ACCESS_DENIED); ok=FALSE;
        }
    }
    guard(0); return ok;
}
static int install(void) {
    tls_slot=TlsAlloc(); if(tls_slot==TLS_OUT_OF_INDEXES) return 0;
    guard(1);
    /* The injector places configuration in the second page of its import
       allocation. Each process owns its copy, while all load one fixed DLL. */
    BYTE *image=(BYTE*)GetModuleHandleW(NULL);
    IMAGE_NT_HEADERS64 *nt=(IMAGE_NT_HEADERS64*)(image+((IMAGE_DOS_HEADER*)image)->e_lfanew);
    DWORD imports=nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT].VirtualAddress;
    SIZE_T got=0;
    if(!imports || !ReadProcessMemory(GetCurrentProcess(),image+imports+4096,&config,sizeof(config),&got)
        || got!=sizeof(config) || (config.magic!=0x44474333 && config.magic!=0x44474334)
        || !config.pipe[0] || !config.ready[0] || config.pipe[255] || config.ready[255]) return 0;
    HMODULE ntdll=GetModuleHandleW(L"ntdll.dll"),kernel=GetModuleHandleW(L"kernelbase.dll");
    /* Resolve before installing hooks: GetProcAddress inside a file hook can
       re-enter the Windows appcompat loader while it holds its internal lock. */
    query_object=(QueryObjectFn)(void*)GetProcAddress(ntdll,"NtQueryObject");
    query_attributes=(QueryAttributesFn)(void*)GetProcAddress(ntdll,"NtQueryAttributesFile");
    query_process=(QueryProcessFn)(void*)GetProcAddress(ntdll,"NtQueryInformationProcess");
    if(!query_object||!query_attributes||!query_process)return 0;
    int status=MH_Initialize();
    if(!status) status=MH_CreateHook(GetProcAddress(ntdll,"NtCreateFile"),hook_create,(void**)&original_create);
    if(!status) status=MH_CreateHook(GetProcAddress(ntdll,"NtOpenFile"),hook_open,(void**)&original_open);
    if(!status) status=MH_CreateHook(GetProcAddress(ntdll,"NtDeleteFile"),hook_delete,(void**)&original_delete);
    if(!status) status=MH_CreateHook(GetProcAddress(ntdll,"NtSetInformationFile"),hook_setinfo,(void**)&original_setinfo);
    if(!status) status=MH_CreateHook(GetProcAddress(kernel,"DeleteFileW"),hook_deletefile,(void**)&original_deletefile);
    if(!status) status=MH_CreateHook(GetProcAddress(kernel,"RemoveDirectoryW"),hook_removedir,(void**)&original_removedir);
    if(!status) status=MH_CreateHook(GetProcAddress(kernel,"MoveFileExW"),hook_movefileex,(void**)&original_movefileex);
    if(!status) status=MH_CreateHook(GetProcAddress(kernel,"CreateProcessInternalW"),hook_process,(void**)&original_process);
    if(!status) status=install_network_hooks();
    if(!status) status=install_behavior_hooks();
    if(!status) status=MH_EnableHook(MH_ALL_HOOKS);
    if(status) return 0;
    HANDLE ready=OpenEventW(EVENT_MODIFY_STATE,FALSE,config.ready);
    if(!ready) return 0;
    int ok=SetEvent(ready); CloseHandle(ready);
    guard(0); return ok;
}
BOOL WINAPI DllMain(HINSTANCE module,DWORD reason,LPVOID reserved) {
    if(reason==DLL_PROCESS_ATTACH) {
        if(!GetModuleFileNameW(module,self_path,1024) || lstrlenW(self_path)>=1023) return FALSE;
        /* /MT links the static MSVC CRT, which needs thread notifications. */
        int installed=install();
        if(!installed && config.magic==0x44474334) {
            /* Collection-only bootstrap is nonfatal, like soft-delete. Do not
             * leave a partially installed set of hooks active. */
            MH_DisableHook(MH_ALL_HOOKS);
            OutputDebugStringW(L"CP5 hook install failed; process continues without collection\n");
            return TRUE;
        }
        return installed;
    }
    return TRUE;
}
__declspec(dllexport) int GuardMarker(void) { return 1; }
