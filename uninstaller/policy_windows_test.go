//go:build windows

package main

import(
 "encoding/json"
 "os"
 "path/filepath"
 "testing"
 "time"
)
func put(t *testing.T,p string,b []byte){t.Helper();if e:=os.MkdirAll(filepath.Dir(p),0700);e!=nil{t.Fatal(e)};if e:=os.WriteFile(p,b,0600);e!=nil{t.Fatal(e)}}
func fixture(t *testing.T)string{
 t.Helper();r:=filepath.Join(t.TempDir(),"ORBIT test");m:=manifest{Format:1,Files:map[string]entry{}}
 for _,n:=range []string{"Setup.exe","Uninstall.exe","Script/Launchers/ORBIT.exe","Script/Composants/app.py"}{p:=filepath.Join(r,filepath.FromSlash(n));put(t,p,[]byte(n));a,e:=sha(p);if e!=nil{t.Fatal(e)};m.Files[n]=a}
 b,_:=json.Marshal(m);put(t,filepath.Join(r,manifestName),b);return r
}
func TestInstallValidation(t *testing.T){r:=fixture(t);p:=filepath.Join(r,"Uninstall.exe");if e:=verifyInstall(r,p,nil);e!=nil{t.Fatal(e)};if e:=verifyInstall(r,p,[]string{r});e==nil{t.Fatal("protected root accepted")};put(t,filepath.Join(r,"Setup.exe"),[]byte("tampered"));if e:=verifyInstall(r,p,nil);e==nil{t.Fatal("modified setup accepted")}}
func TestWrongHelper(t *testing.T){r:=fixture(t);p:=filepath.Join(t.TempDir(),"Uninstall.exe");put(t,p,[]byte("wrong"));if e:=verifyInstall(r,p,nil);e==nil{t.Fatal("incorrect helper accepted")}}
func TestDataPlan(t *testing.T){
 local,temp:=t.TempDir(),t.TempDir();d:=filepath.Join(local,"WindowsActivityExplorer");put(t,filepath.Join(d,"interface.ini"),[]byte("prefs"))
 ext:=filepath.Join(t.TempDir(),"WindowsActivityExplorer");db:=filepath.Join(ext,"activity.db");put(t,db,[]byte("SQLite format 3\x00"));put(t,filepath.Join(ext,"keep.txt"),[]byte("mine"));put(t,db+"-wal",[]byte("wal"))
 b,_:=json.Marshal(map[string]string{"db_path":db});put(t,filepath.Join(d,"settings.json"),b)
 good:=filepath.Join(temp,"orbit-chrome-owned-abcdefgh");put(t,filepath.Join(good,".orbit-temp-owner"),[]byte("ORBIT CHROME SNAPSHOT v1"));put(t,filepath.Join(good,"History"),[]byte("fixture"))
 bad:=filepath.Join(temp,"orbit-chrome-owned-12345678");put(t,filepath.Join(bad,"History"),[]byte("unmarked"));now:=time.Now();os.Chtimes(good,now.Add(-2*time.Hour),now.Add(-2*time.Hour))
 p,e:=planData(local,temp,now);if e!=nil{t.Fatal(e)};if p.Local!=d||len(p.External)!=2||len(p.Temp)!=1||p.Temp[0]!=good{t.Fatalf("incorrect plan: %+v",p)}
 if _,e=os.Stat(filepath.Join(ext,"keep.txt"));e!=nil{t.Fatal("planning mutated data")}
 put(t,filepath.Join(d,"settings.json"),[]byte("{broken"));if _,e=planData(local,temp,now);e==nil{t.Fatal("invalid configuration accepted")}
}
func TestNoData(t *testing.T){p,e:=planData(t.TempDir(),t.TempDir(),time.Now());if e!=nil||p.Local!=""||len(p.External)!=0{t.Fatal(p,e)}}
