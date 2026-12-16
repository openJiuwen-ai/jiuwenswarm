/* Match softdelete.c: do not inject shells that fork, console hosts, Explorer,
 * or MinGW programs. POSIX delete helpers are an explicit existing exception. */
static int child_has_leaf(LPCWSTR image,LPCWSTR leaf) {
 wchar_t path[32768];LPCWSTR slash=wcsrchr(image,L'\\');
 if(!slash||slash-image+lstrlenW(leaf)+2>=32768)return 0;
 CopyMemory(path,image,(slash-image+1)*sizeof(wchar_t));
 lstrcpyW(path+(slash-image+1),leaf);
 return GetFileAttributesW(path)!=INVALID_FILE_ATTRIBUTES;
}
static int child_skip_behavior(LPCWSTR image) {
 LPCWSTR slash=wcsrchr(image,L'\\'),name=slash?slash+1:image;DWORD binary=0;
 if(!GetBinaryTypeW(image,&binary)||binary!=SCS_64BIT_BINARY)return 1;
 if(!_wcsicmp(name,L"conhost.exe")||!_wcsicmp(name,L"openconsole.exe")||!_wcsicmp(name,L"explorer.exe")
    ||child_has_leaf(image,L"libwinpthread-1.dll"))return 1;
 if(!_wcsicmp(name,L"rm.exe")||!_wcsicmp(name,L"rmdir.exe")||!_wcsicmp(name,L"unlink.exe")
    ||!_wcsicmp(name,L"shred.exe"))return 0;
 return child_has_leaf(image,L"msys-2.0.dll")||child_has_leaf(image,L"cygwin1.dll")
    ||(!_wcsicmp(name,L"bash.exe")&&child_has_leaf(image,L"..\\usr\\bin\\bash.exe")
       &&child_has_leaf(image,L"..\\usr\\bin\\msys-2.0.dll"));
}
/* 0 = unchanged image, -1 = rollback failed (must not resume), 1 = installed. */
static int inject_import_child(HANDLE process){
 void *pbi[6]={0};void *image=NULL;BYTE header[4096];SIZE_T got;
 if(query_process(process,0,pbi,sizeof(pbi),NULL)!=0)return 0;
 if(!ReadProcessMemory(process,(BYTE*)pbi[1]+0x10,&image,sizeof(image),&got))return 0;
 if(!ReadProcessMemory(process,image,header,sizeof(header),&got))return 0;
 IMAGE_DOS_HEADER *dos=(IMAGE_DOS_HEADER*)header;
 if(dos->e_magic!=IMAGE_DOS_SIGNATURE||dos->e_lfanew<0||dos->e_lfanew>3000)return 0;
 IMAGE_NT_HEADERS64 *nt=(IMAGE_NT_HEADERS64*)(header+dos->e_lfanew);
 if(nt->OptionalHeader.Magic!=IMAGE_NT_OPTIONAL_HDR64_MAGIC)return 0;
 DWORD old_rva=nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT].VirtualAddress;
 IMAGE_IMPORT_DESCRIPTOR old[128];unsigned count=0;
 if(old_rva){
  for(;count<128;count++){
   if(!ReadProcessMemory(process,(BYTE*)image+old_rva+count*sizeof(old[0]),&old[count],sizeof(old[0]),&got))return 0;
   if(!old[count].Name&&!old[count].FirstThunk&&!old[count].OriginalFirstThunk)break;
  }
  if(count==128)return 0;
 }
 BYTE *remote=NULL;ULONG_PTR start=((ULONG_PTR)image+nt->OptionalHeader.SizeOfImage+65535)&~(ULONG_PTR)65535;
 for(unsigned delta=0;delta<64u*1024u*1024u;delta+=65536){
  remote=(BYTE*)VirtualAllocEx(process,(void*)(start+delta),8192,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);if(remote)break;
 }
 if(!remote)return 0;
 ULONG_PTR distance=remote-(BYTE*)image;if(distance>0xFFFFFFFFu)return 0;DWORD rva=(DWORD)distance;
 BYTE payload[8192]={0};char name[1200];
 CopyMemory(payload+4096,&config,sizeof(config));
 BOOL substituted=FALSE;UINT page=GetACP();
 int len=WideCharToMultiByte(page,page==CP_UTF8?WC_ERR_INVALID_CHARS:WC_NO_BEST_FIT_CHARS,
     self_path,-1,name,sizeof(name),NULL,page==CP_UTF8?NULL:&substituted);if(!len||substituted)return 0;
 unsigned no=((count+2)*sizeof(IMAGE_IMPORT_DESCRIPTOR)+7)&~7u;
 unsigned ilt=(no+len+7)&~7u,iat=ilt+16,bn=iat+16;if(bn+32>4096)return 0;
 IMAGE_IMPORT_DESCRIPTOR *desc=(IMAGE_IMPORT_DESCRIPTOR*)payload;
 unsigned insertion=0;HMODULE soft=GetModuleHandleW(L"jiuwen_softdelete.dll");
 if(soft && count){
  char loaded[1200],imported[1200]={0};
  DWORD n=GetModuleFileNameA(soft,loaded,sizeof(loaded));
  if(!n||n>=sizeof(loaded))return 0;
  for(unsigned i=0;i<sizeof(imported);i++){
   if(!ReadProcessMemory(process,(BYTE*)image+old[0].Name+i,imported+i,1,&got)||got!=1)return 0;
   if(!imported[i])break;
   if(i==sizeof(imported)-1)return 0;
  }
  if(!_stricmp(imported,loaded))insertion=1;
 }
 for(unsigned i=0;i<count;i++)desc[i+(i>=insertion)]=old[i];
 desc[insertion].OriginalFirstThunk=rva+ilt;desc[insertion].Name=rva+no;desc[insertion].FirstThunk=rva+iat;
 CopyMemory(payload+no,name,len);
 *(ULONGLONG*)(payload+ilt)=rva+bn;*(ULONGLONG*)(payload+iat)=rva+bn;CopyMemory(payload+bn+2,"GuardMarker",12);
 if(!WriteProcessMemory(process,remote,payload,sizeof(payload),&got))return 0;
 DWORD previous,tmp;if(!VirtualProtectEx(process,image,sizeof(header),PAGE_READWRITE,&previous))return 0;
 IMAGE_DATA_DIRECTORY entry={rva,(count+2)*sizeof(*desc)},zero={0};
 ULONG_PTR off=(BYTE*)&nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT]-header;
 ULONG_PTR import_off=off;
 int ok=WriteProcessMemory(process,(BYTE*)image+off,&entry,sizeof(entry),&got)&&got==sizeof(entry);
 off=(BYTE*)&nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_BOUND_IMPORT]-header;
 ok=ok&&WriteProcessMemory(process,(BYTE*)image+off,&zero,sizeof(zero),&got)&&got==sizeof(zero);
 if(!ok) {
  if(!WriteProcessMemory(process,(BYTE*)image+import_off,header+import_off,sizeof(entry),&got)||got!=sizeof(entry)
     ||!WriteProcessMemory(process,(BYTE*)image+off,header+off,sizeof(zero),&got)||got!=sizeof(zero))ok=-1;
 }
 if(!VirtualProtectEx(process,image,sizeof(header),previous,&tmp))ok=-1;
 return ok;
}
