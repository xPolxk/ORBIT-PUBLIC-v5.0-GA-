/* Native x64 GUI bootstrap. No shell, no elevation, no network. */
typedef unsigned short W; typedef unsigned long D; typedef int B; typedef void *H;
typedef struct { D cb; W *reserved,*desktop,*title; D x,y,xsize,ysize,xchars,ychars,fill,flags; unsigned short show,reserved2; unsigned char *reserved3; H in,out,err; } START;
typedef struct { H process,thread; D pid,tid; } PROCESS;
#define IMP __declspec(dllimport)
IMP D __stdcall GetModuleFileNameW(H,W*,D);
IMP D __stdcall GetWindowsDirectoryW(W*,D);
IMP D __stdcall GetEnvironmentVariableW(const W*,W*,D);
IMP D __stdcall GetFileAttributesW(const W*);
IMP D __stdcall SearchPathW(const W*,const W*,const W*,D,W*,W**);
IMP B __stdcall CreateProcessW(const W*,W*,void*,void*,B,D,void*,const W*,START*,PROCESS*);
IMP B __stdcall CloseHandle(H); IMP void __stdcall ExitProcess(D);
IMP int __stdcall MessageBoxW(H,const W*,const W*,unsigned int);
static W root[32768], exe[32768], script[32768], cmd[32768], env[32768];
static START si; static PROCESS pi;
static D len(const W*s){D i=0;while(s[i])++i;return i;}
static void fail(const W*msg){MessageBoxW(0,msg,L"O.R.B.I.T.",16);ExitProcess(1);}
static void add(W*d,const W*s){D i=len(d),j=0;while(s[j]){if(i>=32767)fail(L"Chemin trop long.");d[i++]=s[j++];}d[i]=0;}
static void set(W*d,const W*s){d[0]=0;add(d,s);}
static void parent(W*d){D n=len(d);while(n && d[n-1]!=L'\\')--n;if(!n)fail(L"Dossier ORBIT invalide.");d[n-1]=0;}
static B exists(const W*p){D a=GetFileAttributesW(p);return a!=0xffffffffUL && !(a&16) && !(a&1024);}
static B start(void){si.cb=sizeof(si);return CreateProcessW(exe,cmd,0,0,0,0x08000000UL,0,root,&si,&pi);}
void entry(void){
 D n=GetModuleFileNameW(0,root,32768);if(!n||n>=32768)fail(L"Dossier ORBIT invalide.");parent(root);
#if ROLE==2
 set(exe,root);add(exe,L"\\Script\\Composants\\ORBIT.exe");if(!exists(exe))fail(L"ORBIT n'est pas encore prepare. Lancez Setup.exe.");
 set(cmd,L"\"");add(cmd,exe);add(cmd,L"\"");
#else
 #if ROLE==1
 parent(root);
 #endif
 set(script,root);add(script,L"\\Script\\Composants\\scripts\\public_release\\setup_gui.py");
 if(!exists(script))fail(L"Composants introuvables. Conservez le dossier Script.");
 set(exe,root);add(exe,L"\\Script\\Python\\pythonw.exe");B py=0;
 if(!exists(exe)){
   n=GetWindowsDirectoryW(exe,32768);if(n && n<32750)add(exe,L"\\pyw.exe");else exe[0]=0;py=exists(exe);
   if(!py){n=GetEnvironmentVariableW(L"LOCALAPPDATA",exe,32768);if(n && n<32710)add(exe,L"\\Programs\\Python\\Launcher\\pyw.exe");else exe[0]=0;py=exists(exe);}
   if(!py){n=GetEnvironmentVariableW(L"PATH",env,32768);if(!n||n>=32768)fail(L"Python 3.11+ avec Tk est requis pour ce paquet de qualification.");n=SearchPathW(env,L"pyw.exe",0,32768,exe,0);py=n && n<32768 && exists(exe);}
   if(!py){n=SearchPathW(env,L"pythonw.exe",0,32768,exe,0);if(!n||n>=32768||!exists(exe))fail(L"Python 3.11+ avec Tk est requis pour ce paquet de qualification.");}
 }
 set(cmd,L"\"");add(cmd,exe);add(cmd,L"\"");if(py)add(cmd,L" -3");add(cmd,L" -I \"");add(cmd,script);add(cmd,L"\"");
 #if ROLE==1
 add(cmd,L" --odk");
 #endif
#endif
 if(!start())fail(L"Impossible de demarrer. Consultez le guide dans Read me.");CloseHandle(pi.thread);CloseHandle(pi.process);
#if ROLE==2
 set(exe,root);add(exe,L"\\Script\\Launchers\\Splash.exe");
 if(exists(exe)){set(cmd,L"\"");add(cmd,exe);add(cmd,L"\"");if(start()){CloseHandle(pi.thread);CloseHandle(pi.process);}}
#endif
 ExitProcess(0);
}
