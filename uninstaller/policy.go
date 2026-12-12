// O.R.B.I.T. uninstaller: read-only plan and validation. No operating-system history is removed.
package main

import (
 "crypto/sha256"
 "encoding/hex"
 "encoding/json"
 "errors"
 "fmt"
 "io"
 "io/fs"
 "os"
 "path/filepath"
 "regexp"
 "strings"
 "time"
)

const manifestName = "Script/PUBLIC_MANIFEST.json"
type entry struct { Bytes int64 `json:"bytes"`; SHA string `json:"sha256"` }
type manifest struct { Format int; Files map[string]entry }
type dataPlan struct { Local string; External []string; Temp []string }
func equal(a,b string) bool { return strings.EqualFold(filepath.Clean(a),filepath.Clean(b)) }
func inside(child,parent string) bool {
 r,e:=filepath.Rel(parent,child)
 return e==nil && r!="." && r!=".." && !strings.HasPrefix(r,".."+string(os.PathSeparator)) && !filepath.IsAbs(r)
}
func readSmall(path string,max int64)([]byte,error) {
 if e:=plain(path,false);e!=nil{return nil,e}
 f,e:=os.Open(path);if e!=nil{return nil,e};defer f.Close()
 b,e:=io.ReadAll(io.LimitReader(f,max+1));if e==nil&&int64(len(b))>max{e=errors.New("Fichier de contrôle trop volumineux.")};return b,e
}
func sha(path string)(entry,error) {
 if e:=plain(path,false);e!=nil{return entry{},e}
 f,e:=os.Open(path);if e!=nil{return entry{},e};defer f.Close()
 h:=sha256.New();n,e:=io.Copy(h,f);return entry{n,hex.EncodeToString(h.Sum(nil))},e
}
func plain(path string,dir bool)error{
 i,e:=os.Lstat(path);if e!=nil{return e}
 if linked(i)|| (dir&&!i.IsDir()) || (!dir&&!i.Mode().IsRegular()){return fmt.Errorf("Lien ou type de fichier non autorisé : %s",path)}
 return nil
}
func pathChain(path string)error{
 if !filepath.IsAbs(path)||filepath.VolumeName(path)==""||strings.HasPrefix(path,"\\") {return errors.New("Chemin local absolu requis.")}
 for p:=filepath.Clean(path);;p=filepath.Dir(p){
  if e:=plain(p,true);e!=nil{return e};if filepath.Dir(p)==p{break}
 }
 return nil
}
func safeTree(path string)error{
 if e:=pathChain(path);e!=nil{return e}
 n:=0
 return filepath.WalkDir(path,func(p string,d fs.DirEntry,e error)error{
  if e!=nil{return e};n++;if n>150000{return errors.New("Dossier trop volumineux : retrait manuel requis.")}
  return plain(p,d.IsDir())
 })
}
func protected(path string,roots []string)bool{
 if equal(path,filepath.Dir(path)){return true}
 for _,p:=range roots{if p!=""&&(equal(path,p)||inside(p,path)){return true}}
 return false
}
func verifyInstall(root,self string,protectedRoots []string)error{
 if protected(root,protectedRoots){return errors.New("Dossier système, profil ou racine protégé.")}
 if e:=pathChain(root);e!=nil{return e}
 b,e:=readSmall(filepath.Join(root,manifestName),8<<20);if e!=nil{return e}
 var m manifest;if e=json.Unmarshal(b,&m);e!=nil||m.Format!=1{return errors.New("Manifeste ORBIT invalide.")}
 for _,name:=range []string{"Setup.exe","Uninstall.exe","Script/Launchers/ORBIT.exe","Script/Composants/app.py"}{
  p:=filepath.Join(root,filepath.FromSlash(name));if e:=pathChain(filepath.Dir(p));e!=nil{return e}
  want,ok:=m.Files[name];got,e:=sha(p);if !ok||e!=nil||got!=want{return fmt.Errorf("Composant ORBIT non reconnu : %s",name)}
 }
 a,e:=sha(self);if e!=nil||a!=m.Files["Uninstall.exe"]{return errors.New("Désinstallateur non conforme au paquet.")}
 return safeTree(root)
}
func exists(path string)(bool,error){_,e:=os.Lstat(path);if os.IsNotExist(e){return false,nil};return e==nil,e}
func sqlite(path string)error{
 if e:=plain(path,false);e!=nil{return e}
 f,e:=os.Open(path);if e!=nil{return e};defer f.Close()
 b:=make([]byte,16);if _,e=io.ReadFull(f,b);e!=nil||string(b)!="SQLite format 3\x00"{return errors.New("Base SQLite non reconnue.")}
 return nil
}
var backupName=regexp.MustCompile("^activity[.]db[.]avant-migration-v[0-9]+-[0-9a-f]{32}[.]bak$")
var tempName=regexp.MustCompile("^orbit-chrome-owned-[a-z0-9_]{8}$")
func planData(local,temp string,now time.Time)(dataPlan,error){
 var p dataPlan
 if local==""||!filepath.IsAbs(local)||!filepath.IsAbs(temp){return p,errors.New("Dossiers utilisateur indisponibles.")}
 if e:=pathChain(local);e!=nil{return p,e}
 data:=filepath.Join(local,"WindowsActivityExplorer")
 ok,e:=exists(data);if e!=nil{return p,e}
 if ok {
  if e=safeTree(data);e!=nil{return p,e};p.Local=data
  config:=filepath.Join(data,"settings.json")
  if ok,e=exists(config);e!=nil{return p,e}else if ok{
   b,e:=readSmall(config,1<<20);if e!=nil{return p,e}
   var cfg struct{DB string `json:"db_path"`};if e=json.Unmarshal(b,&cfg);e!=nil||!filepath.IsAbs(cfg.DB)||!strings.EqualFold(filepath.Base(cfg.DB),"activity.db")||!strings.EqualFold(filepath.Base(filepath.Dir(cfg.DB)),"WindowsActivityExplorer"){return p,errors.New("Emplacement de stockage personnalisé invalide : données conservées.")}
   dir:=filepath.Dir(cfg.DB)
   if !equal(dir,data){
    if e=pathChain(dir);e!=nil{return p,e};if e=sqlite(cfg.DB);e!=nil{return p,e}
    files,e:=os.ReadDir(dir);if e!=nil{return p,e}
    for _,f:=range files{
     name:=f.Name();switch {case name=="activity.db",name=="activity.db-wal",name=="activity.db-shm",name=="activity.db-journal",backupName.MatchString(name):
      item:=filepath.Join(dir,name);if e=plain(item,false);e!=nil{return p,e};if backupName.MatchString(name){if e=sqlite(item);e!=nil{return p,e}};p.External=append(p.External,item)
     }
    }
   }
  }
 }
 // Never remove a temporary directory merely by prefix; apply original ownership contract.
 if e:=pathChain(temp);e!=nil{return p,e}
 items,e:=os.ReadDir(temp);if e!=nil{return p,e}
 for _,d:=range items{
  if !tempName.MatchString(d.Name()){continue};path:=filepath.Join(temp,d.Name())
  i,e:=os.Lstat(path);if e!=nil||linked(i)||!i.IsDir()||now.Sub(i.ModTime())<time.Hour{continue}
  marker,e:=readSmall(filepath.Join(path,".orbit-temp-owner"),64);if e!=nil||string(marker)!="ORBIT CHROME SNAPSHOT v1"{continue}
  files,e:=os.ReadDir(path);if e!=nil{continue};valid:=true
  for _,f:=range files{
   switch f.Name(){case ".orbit-temp-owner","History","History-wal","History-shm","History-journal":default:valid=false}
   if plain(filepath.Join(path,f.Name()),false)!=nil{valid=false}
  }
  if valid{p.Temp=append(p.Temp,path)}
 }
 return p,nil
}
