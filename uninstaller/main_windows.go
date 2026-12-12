//go:build windows

package main

import (
 "errors"
 "fmt"
 "io"
 "os"
 "os/exec"
 "path/filepath"
 "runtime"
 "strings"
 "syscall"
 "time"
 "unsafe"
)

var user32=syscall.NewLazyDLL("user32.dll")
var kernel=syscall.NewLazyDLL("kernel32.dll")
var shell=syscall.NewLazyDLL("shell32.dll")
func wide(s string)*uint16 {p,e:=syscall.UTF16PtrFromString(s);if e!=nil{panic(e)};return p}
func ptr(p unsafe.Pointer)uintptr{return uintptr(p)}
func msg(s string,flags uintptr)uintptr{r,_,_:=user32.NewProc("MessageBoxW").Call(0,ptr(unsafe.Pointer(wide(s))),ptr(unsafe.Pointer(wide("O.R.B.I.T. — Uninstall"))),flags);return r}
func notice(s string){msg(s,0x40)}
func warn(s string){msg(s,0x30)}
func yes(s string)bool{return msg(s,0x24|0x100)==6}
func linked(i os.FileInfo)bool{
 a,ok:=i.Sys().(*syscall.Win32FileAttributeData)
 return !ok||a.FileAttributes&0x400!=0||i.Mode()&os.ModeSymlink!=0
}
func knownRoots()[]string{
 h,_:=os.UserHomeDir()
 return []string{h,os.Getenv("LOCALAPPDATA"),os.Getenv("APPDATA"),os.Getenv("WINDIR"),os.Getenv("ProgramFiles"),os.Getenv("ProgramFiles(x86)"),os.Getenv("ProgramData"),os.TempDir(),filepath.Join(h,"Desktop"),filepath.Join(h,"Documents"),filepath.Join(h,"Downloads")}
}
func systemExe(name string)string{return filepath.Join(os.Getenv("SystemRoot"),"System32",name)}
func ps(code string,env ...string)*exec.Cmd{
 c:=exec.Command(systemExe("WindowsPowerShell\\v1.0\\powershell.exe"),"-NoLogo","-NoProfile","-NonInteractive","-Command",code)
 c.SysProcAttr=&syscall.SysProcAttr{HideWindow:true,CreationFlags:0x08000000};c.Env=append(os.Environ(),env...);c.Dir=os.TempDir();return c
}
// Verify only the shortcut created by Setup, not other shortcuts or registry entries.
func removeShortcut(root string)error{
 code:="$ErrorActionPreference='Stop'; $s=New-Object -ComObject WScript.Shell; $p=Join-Path ($s.SpecialFolders.Item('Desktop')) 'ORBIT.lnk'; if(Test-Path -LiteralPath $p){$i=Get-Item -LiteralPath $p -Force; if(($i.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){throw 'Raccourci lie'}; $l=$s.CreateShortcut($p); if([string]::Equals([IO.Path]::GetFullPath($l.TargetPath),$env:ORBIT_UNINSTALL_TARGET,[StringComparison]::OrdinalIgnoreCase)){Remove-Item -LiteralPath $p -ErrorAction Stop}}"
 return ps(code,"ORBIT_UNINSTALL_TARGET="+filepath.Join(root,"ORBIT.exe")).Run()
}
type shellOp struct{HWND uintptr; Func uint32; From,To uintptr; Flags uint16; Aborted int32; Mapping,Title uintptr}
func recycle(path string)error{
 if ok,e:=exists(path);e!=nil||!ok{return e}
 // Use standard Windows deletion UI: recycle where supported, explicit Windows
 // confirmation if permanent removal is necessary. No force/no-confirm flags.
 b,e:=syscall.UTF16FromString(path);if e!=nil{return e};b=append(b,0)
 op:=shellOp{Func:3,From:ptr(unsafe.Pointer(&b[0])),Flags:0x40|0x4000}
 r,_,_:=shell.NewProc("SHFileOperationW").Call(ptr(unsafe.Pointer(&op)))
 runtime.KeepAlive(b)
 if r!=0||op.Aborted!=0{return fmt.Errorf("Suppression annulée ou incomplète (%d) : %s",r,path)}
 if ok,e:=exists(path);e!=nil||ok{return fmt.Errorf("Élément encore présent : %s",path)}
 return nil
}
func waitExit(pid uint32)error{
 h,_,_:=kernel.NewProc("OpenProcess").Call(0x100000,0,uintptr(pid))
 if h==0{return nil}
 defer syscall.CloseHandle(syscall.Handle(h))
 r,_,_:=kernel.NewProc("WaitForSingleObject").Call(h,20000)
 if r!=0{return errors.New("Le lanceur n'a pas terminé. Réessayez.")}
 return nil
}
func checkIdle(root string,full bool)error{
 local:=filepath.Join(os.Getenv("LOCALAPPDATA"),"WindowsActivityExplorer","orbit-instance.lock")
 if ok,e:=exists(local);e!=nil{return e}else if ok{return errors.New("Fermez ORBIT via Quitter dans la zone de notification. Un verrou d'instance subsiste ; aucune suppression effectuée.")}
 snap,e:=syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS,0);if e!=nil{return e};defer syscall.CloseHandle(snap)
 var p syscall.ProcessEntry32;p.Size=uint32(unsafe.Sizeof(p))
 e=syscall.Process32First(snap,&p)
 for e==nil{
  name:=strings.ToLower(syscall.UTF16ToString(p.ExeFile[:]))
  switch name{
  case "orbit.exe","orbit-rd.exe","odk.exe","splash.exe","setup.exe":
   h,_,_:=kernel.NewProc("OpenProcess").Call(0x1000,0,uintptr(p.ProcessID))
   if h==0{
    if name=="orbit.exe"||name=="orbit-rd.exe"||name=="odk.exe"{return errors.New("Impossible de vérifier un processus ORBIT/ODK. Fermez toutes les instances.")}
   }else{
    var b [32768]uint16;n:=uint32(len(b))
    ok,_,_:=kernel.NewProc("QueryFullProcessImageNameW").Call(h,0,ptr(unsafe.Pointer(&b[0])),ptr(unsafe.Pointer(&n)))
    syscall.CloseHandle(syscall.Handle(h))
    if ok==0&&(name=="orbit.exe"||name=="orbit-rd.exe"||name=="odk.exe"){return errors.New("Processus ORBIT/ODK non vérifiable.")}
    if ok!=0&&(inside(syscall.UTF16ToString(b[:n]),root)||(full&&(name=="orbit.exe"||name=="orbit-rd.exe"||name=="odk.exe"))){return errors.New("Fermez ORBIT, ODK et Setup avant de désinstaller.")}
   }
  }
  e=syscall.Process32Next(snap,&p)
 }
 if e!=syscall.ERROR_NO_MORE_FILES{return e}
 for _,name:=range []string{".odk.lock",".orbit-build.lock"}{
  path:=filepath.Join(root,"Script","Composants",name)
  if ok,e:=exists(path);e!=nil{return e}else if ok{
   if e=plain(path,false);e!=nil{return e}
   h,e:=syscall.CreateFile(wide(path),syscall.GENERIC_READ|syscall.GENERIC_WRITE,0,nil,syscall.OPEN_EXISTING,0,0)
   if e!=nil{return errors.New("ODK ou compilation encore active : fermez-les.")}
   syscall.CloseHandle(h)
  }
 }
 return nil
}
func cleanup(self string){
 // Remove only this helper and its now-empty temporary directory, after exit.
 code:="$ErrorActionPreference='Stop'; Wait-Process -Id ([int]$env:ORBIT_UNINSTALL_PID) -ErrorAction SilentlyContinue; for($i=0;$i -lt 20;$i++){try{Remove-Item -LiteralPath $env:ORBIT_UNINSTALL_HELPER -ErrorAction Stop; break}catch{Start-Sleep -Milliseconds 250}}; if((Test-Path -LiteralPath $env:ORBIT_UNINSTALL_HELPER) -eq $false){[IO.Directory]::Delete([IO.Path]::GetDirectoryName($env:ORBIT_UNINSTALL_HELPER),$false)}"
 if e:=ps(code,fmt.Sprintf("ORBIT_UNINSTALL_PID=%d",os.Getpid()),"ORBIT_UNINSTALL_HELPER="+self).Start();e!=nil{warn("Le petit lanceur temporaire n'a pas pu être programmé pour le nettoyage : "+self)}
}
func run(root,self string){
 // The data directory is shared by every installed copy; never remove a parent or child of it as an app root.
 data:=filepath.Join(os.Getenv("LOCALAPPDATA"),"WindowsActivityExplorer")
 if equal(root,data)||inside(root,data)||inside(data,root){warn("Le dossier programme chevauche les données ORBIT. Retrait automatique refusé.");return}
 if e:=verifyInstall(root,self,knownRoots());e!=nil{warn(e.Error());return}
 if !yes("Désinstaller O.R.B.I.T. ?\n\nDossier : "+root+"\n\nFermez ORBIT, ODK et Setup. Le dossier entier sera retiré, y compris les rapports ODK qui s'y trouvent. Copiez d'abord vos fichiers personnels éventuels.\n\nOui : continuer. Non : annuler."){return}
 choice:=msg("Choisissez le mode de désinstallation.\n\nOui : complète (logiciel + historique, réglages et données ORBIT de ce compte, partagés entre toutes les versions).\n\nNon : standard (logiciel + raccourci uniquement, données AppData conservées).\n\nAnnuler : ne rien supprimer.",0x23|0x300)
 if choice!=6&&choice!=7{return};full:=choice==6
 if e:=checkIdle(root,full);e!=nil{warn(e.Error());return}
 var p dataPlan
 if full{
  var e error;p,e=planData(os.Getenv("LOCALAPPDATA"),os.TempDir(),time.Now());if e!=nil{warn("Nettoyage complet refusé : "+e.Error());return}
  lines:=[]string{"Supprimer également les données ORBIT de toutes les installations de ce compte ?","Les archives intégrées et préférences seront retirées. Les sauvegardes/exportations manuelles ailleurs, les journaux Windows et le navigateur resteront intacts."}
  if p.Local!=""{lines=append(lines,p.Local)};lines=append(lines,p.External...);lines=append(lines,fmt.Sprintf("Copies temporaires ORBIT identifiées : %d",len(p.Temp)))
  if !yes(strings.Join(lines,"\n\n")+"\n\nWindows peut demander une confirmation de suppression définitive si la corbeille n'est pas disponible."){return}
 }
 if e:=verifyInstall(root,self,knownRoots());e!=nil{warn(e.Error());return}
 if e:=checkIdle(root,full);e!=nil{warn(e.Error());return}
 if full{
  // Replan after the confirmation; refuse changed paths rather than silently broaden scope.
  q,e:=planData(os.Getenv("LOCALAPPDATA"),os.TempDir(),time.Now())
  if e!=nil||q.Local!=p.Local||strings.Join(q.External,"\x00")!=strings.Join(p.External,"\x00")||strings.Join(q.Temp,"\x00")!=strings.Join(p.Temp,"\x00"){warn("Les données ont changé. Aucune suppression effectuée ; relancez.");return}
  for _,path:=range append(append([]string{},p.External...),p.Temp...){
   if e=recycle(path);e!=nil{warn("Nettoyage interrompu. Certaines données ont peut-être déjà été retirées.\n"+e.Error());return}
  }
  if p.Local!=""{if e=recycle(p.Local);e!=nil{warn("Nettoyage incomplet : "+e.Error());return}}
 }
 if e:=recycle(root);e!=nil{warn("Désinstallation incomplète : "+e.Error());return}
 if e:=removeShortcut(root);e!=nil{warn("Dossier retiré, mais le raccourci n'a pas pu être vérifié/supprimé. Supprimez manuellement le raccourci ORBIT s'il pointe vers l'ancien dossier.");return}
 if full{notice("Désinstallation terminée. Les données ORBIT identifiées ont été retirées. Les éléments mis à la corbeille restent récupérables jusqu'à vidage. Les exports manuels et traces Windows n'ont pas été modifiés.")}else{notice("Désinstallation terminée. Les données et préférences AppData ont été conservées. Les éléments placés dans la corbeille restent récupérables.")}
}
func main(){
 self,e:=os.Executable();if e!=nil{return}
 if len(os.Args)==2&&os.Args[1]=="--selftest"{if e=plain(self,false);e!=nil{os.Exit(1)};return}
 if len(os.Args)==4&&os.Args[1]=="--worker"{
  if !inside(self,os.TempDir())||!strings.HasPrefix(filepath.Base(filepath.Dir(self)),"orbit-uninstall-"){warn("Lanceur temporaire invalide.");return}
  var pid uint32;if _,e=fmt.Sscan(os.Args[3],&pid);e!=nil||pid==0{return}
  defer cleanup(self)
  if e=waitExit(pid);e!=nil{warn(e.Error());return}
  run(os.Args[2],self);return
 }
 if len(os.Args)!=1{return}
 root:=filepath.Dir(self);if e=verifyInstall(root,self,knownRoots());e!=nil{warn("Désinstallation refusée : "+e.Error());return}
 temp,e:=os.MkdirTemp("","orbit-uninstall-");if e!=nil{warn(e.Error());return}
 helper:=filepath.Join(temp,"Uninstall.exe");in,e:=os.Open(self);if e!=nil{os.Remove(temp);warn(e.Error());return}
 out,e:=os.OpenFile(helper,os.O_CREATE|os.O_EXCL|os.O_WRONLY,0700)
 if e==nil{_,e=io.Copy(out,in);ce:=out.Close();if e==nil{e=ce}};in.Close()
 if e!=nil{os.Remove(helper);os.Remove(temp);warn(e.Error());return}
 cmd:=exec.Command(helper,"--worker",root,fmt.Sprint(os.Getpid()));cmd.Dir=temp
 if e=cmd.Start();e!=nil{os.Remove(helper);os.Remove(temp);warn(e.Error());return}
}
