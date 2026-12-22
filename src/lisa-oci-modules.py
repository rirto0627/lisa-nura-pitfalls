from pathlib import Path
import subprocess, shutil, sys, tarfile
build, out = map(Path, sys.argv[1:])
release=(build/"include/config/kernel.release").read_text().strip()
paths=list(build.rglob("*.ko"))
def key(s): return s.replace("-","_")
by_name={}
for p in paths:
    by_name.setdefault(key(p.stem),[]).append(p)
builtins={key(Path(line.strip()).stem) for line in (build/"modules.builtin").read_text().splitlines()}
stage=out/"lib/modules"/release
stage.mkdir(parents=True,exist_ok=True)
wanted=["msm_drm","xiaomi_touch","goodix_core","hwid","icnss2","wlan","cnss2","mi_cnss_statistic","wlan_firmware_service_v01","device_management_service_v01"]
seen=set()
def visit(name, required=True):
    name=key(name)
    if name in seen or name in builtins: return
    choices=by_name.get(name,[])
    if not choices:
        if required: raise RuntimeError(f"required module not built: {name}")
        print(f"optional module absent: {name}")
        return
    if len(choices)!=1: raise RuntimeError(f"ambiguous module {name}: {choices}")
    p=choices[0]
    seen.add(name)
    depends=subprocess.check_output(["/usr/sbin/modinfo","-F","depends",p],text=True).strip()
    for dep in filter(None,depends.split(",")): visit(dep)
    target=stage/"kernel"/p.relative_to(build)
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(p,target)
    subprocess.run(["/usr/lib/llvm-14/bin/llvm-strip","--strip-debug",target],check=True)
    vermagic=subprocess.check_output(["/usr/sbin/modinfo","-F","vermagic",target],text=True).strip()
    if not vermagic.startswith(release+" "): raise RuntimeError(f"module ABI mismatch {name}: {vermagic}")
    print(name,vermagic)
for i,name in enumerate(wanted): visit(name,i<3 or name in ("icnss2","wlan"))
for n in ["modules.builtin","modules.builtin.modinfo"]:
    if (build/n).exists(): shutil.copy2(build/n,stage/n)
subprocess.run(["/usr/sbin/depmod","-b",str(out),release],check=True)
