/* Freestanding ARM64 initramfs diagnostic. No internal disks are mounted. */
enum {
    SYS_MKNODAT=33, SYS_MKDIRAT=34, SYS_UMOUNT=39, SYS_MOUNT=40,
    SYS_OPENAT=56, SYS_CLOSE=57, SYS_READ=63, SYS_WRITE=64,
    SYS_PREAD64=67, SYS_FSYNC=82, SYS_SLEEP=101, SYS_REBOOT=142,
};
enum {
    CWD=-100, O_RDONLY=0, O_WRONLY=1, O_CREAT=64, O_TRUNC=512,
    MS_RDONLY=1, MS_NOSUID=2, MS_NODEV=4, MS_NOEXEC=8,
};
#define P(x) ((long) (x))

static long sys6(long number, long a, long b, long c, long d, long e, long f)
{
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x4 __asm__("x4") = e;
    register long x5 __asm__("x5") = f;
    register long x8 __asm__("x8") = number;
    __asm__ volatile("svc 0" : "+r"(x0)
        : "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5), "r"(x8) : "memory");
    return x0;
}
#define S(n,a,b,c,d) sys6(n,a,b,c,d,0,0)

static long read_file(const char *path, void *buf, long cap)
{
    long fd = S(SYS_OPENAT, CWD, P(path), O_RDONLY, 0);
    if (fd < 0) return fd;
    long got = S(SYS_READ, fd, P(buf), cap, 0);
    S(SYS_CLOSE, fd, 0, 0, 0);
    return got;
}

static long mount_fs(const char *source, const char *target, const char *type,
                     unsigned flags, const char *options)
{
    return sys6(SYS_MOUNT, P(source), P(target), P(type), flags, P(options), 0);
}

static void log_text(long fd, const char *text)
{
    long n = 0;
    while (text[n]) ++n;
    S(SYS_WRITE, fd, P(text), n, 0);
}

static void log_number(long fd, long value)
{
    char buf[32];
    int i = sizeof(buf);
    buf[--i] = '\n';
    unsigned long magnitude = (unsigned long)(value < 0 ? -value : value);
    do { buf[--i] = '0' + magnitude % 10; magnitude /= 10; } while (magnitude);
    if (value < 0) buf[--i] = '-';
    S(SYS_WRITE, fd, P(buf+i), sizeof(buf)-i, 0);
}

static void sleep_seconds(long seconds)
{
    const long spec[] = {seconds, 0};
    S(SYS_SLEEP, P(spec), 0, 0, 0);
}

static void back_to_fastboot(long seconds)
{
    sleep_seconds(seconds);
    for (;;) {
        S(SYS_REBOOT, 0xfee1dead, 672274793, 0xa1b2c3d4, P("bootloader"));
        sleep_seconds(12);
    }
}

static long make_block(const char *sys_path, const char *node)
{
    char text[32];
    long n = read_file(sys_path, text, sizeof(text));
    if (n <= 3 || n >= (long)sizeof(text)) return -1;
    unsigned major = 0, minor = 0;
    int i = 0;
    while (i < n && text[i] >= '0' && text[i] <= '9') major = major * 10 + (text[i++] - '0');
    if (i >= n || text[i++] != ':' || i >= n || text[i] < '0' || text[i] > '9') return -1;
    while (i < n && text[i] >= '0' && text[i] <= '9') minor = minor * 10 + (text[i++] - '0');
    if (major != 179 || minor > 255) return -1;
    return S(SYS_MKNODAT, CWD, P(node), 0060600, (major << 8) | minor);
}

static int matches_uuid(const char *node, const unsigned char *uuid)
{
    unsigned char sb[120];
    long fd = S(SYS_OPENAT, CWD, P(node), O_RDONLY, 0);
    if (fd < 0) return 0;
    long n = sys6(SYS_PREAD64, fd, P(sb), sizeof(sb), 1024, 0, 0);
    S(SYS_CLOSE, fd, 0, 0, 0);
    if (n != sizeof(sb) || sb[56] != 0x53 || sb[57] != 0xef) return 0;
    for (int i=0; i<16; ++i) if (sb[104+i] != uuid[i]) return 0;
    return 1;
}

static void stage_error(long log, const char *stage, long status)
{
    log_text(log, "failure=");
    log_text(log, stage);
    log_text(log, " rc=");
    log_number(log, status);
    S(SYS_FSYNC, log, 0, 0, 0);
    back_to_fastboot(10);
}

static void need(long fd, const char *step, long value)
{
    if (value < 0) stage_error(fd, step, value);
}

static void directory(long fd, const char *path, int mode)
{
    long value = S(SYS_MKDIRAT,CWD,P(path),mode,0);
    if (value < 0 && value != -17) stage_error(fd,path,value);
}

static void node(long fd, const char *path, int mode, int major, int minor)
{
    long value = S(SYS_MKNODAT,CWD,P(path),mode,(major<<8)|minor);
    if (value < 0 && value != -17) stage_error(fd,path,value);
}

static void put_text(long fd, const char *path, const char *text)
{
    long out = S(SYS_OPENAT,CWD,P(path),O_WRONLY|O_CREAT|O_TRUNC,0644);
    need(fd,path,out);
    log_text(out,text);
    S(SYS_CLOSE,out,0,0,0);
}

static void write_all(long fd, long out, const char *buf, long n)
{
    while (n > 0) {
        long written = S(SYS_WRITE,out,P(buf),n,0);
        if (written <= 0) stage_error(fd,"write-runtime-file",written);
        n -= written;
        buf += written;
    }
}

static void copy_file(long log, const char *source, const char *destination, int mode)
{
    char buffer[4096];
    long in = S(SYS_OPENAT,CWD,P(source),O_RDONLY,0);
    need(log,source,in);
    long out = S(SYS_OPENAT,CWD,P(destination),O_WRONLY|O_CREAT|O_TRUNC,mode);
    need(log,destination,out);
    for (;;) {
        long n = S(SYS_READ,in,P(buffer),sizeof(buffer),0);
        need(log,source,n);
        if (!n) break;
        write_all(log,out,buffer,n);
    }
    S(SYS_CLOSE,in,0,0,0);
    S(SYS_CLOSE,out,0,0,0);
}

static void boot_nura(long log, const char *root, const char *boot)
{
    static const char target[] = "/lisa-state/newroot";
    static const char *const argv[] = {"busybox","switch_root",target,"/sbin/init",0};
    static const char *const envp[] = {"PATH=/sbin:/bin:/usr/sbin:/usr/bin","TERM=linux",0};

    directory(log,"/lisa-state/ram",0755);
    directory(log,target,0755);
    need(log,"overlay-tmpfs",mount_fs("tmpfs","/lisa-state/ram","tmpfs",0,"mode=0755,size=1024m"));
    directory(log,"/lisa-state/ram/upper",0755);
    directory(log,"/lisa-state/ram/work",0755);
    need(log,"mount-overlay",mount_fs("overlay",target,"overlay",0,
        "lowerdir=/lisa-state/root,upperdir=/lisa-state/ram/upper,workdir=/lisa-state/ram/work"));

    directory(log,"/lisa-state/newroot/mnt",0755);
    directory(log,"/lisa-state/newroot/mnt/lisa-sd-root",0755);
    directory(log,"/lisa-state/newroot/boot",0755);
    directory(log,"/lisa-state/newroot/sys",0755);
    directory(log,"/lisa-state/newroot/proc",0755);
    directory(log,"/lisa-state/newroot/dev",0755);
    directory(log,"/lisa-state/newroot/run",0755);
    need(log,"bind-root-sd",mount_fs(root,"/lisa-state/newroot/mnt/lisa-sd-root",0,4096,0));
    need(log,"bind-boot-sd",mount_fs(boot,"/lisa-state/newroot/boot",0,4096,0));
    need(log,"bind-sys",mount_fs("/sys","/lisa-state/newroot/sys",0,4096,0));
    need(log,"bind-proc",mount_fs("/proc","/lisa-state/newroot/proc",0,4096,0));
    need(log,"mount-dev",mount_fs("tmpfs","/lisa-state/newroot/dev","tmpfs",2,"mode=0755"));
    need(log,"mount-run",mount_fs("tmpfs","/lisa-state/newroot/run","tmpfs",6,"mode=0755,size=384m"));

    node(log,"/lisa-state/newroot/dev/null",0020666,1,3);
    node(log,"/lisa-state/newroot/dev/zero",0020666,1,5);
    node(log,"/lisa-state/newroot/dev/random",0020666,1,8);
    node(log,"/lisa-state/newroot/dev/urandom",0020666,1,9);
    node(log,"/lisa-state/newroot/dev/console",0020600,5,1);
    node(log,"/lisa-state/newroot/dev/tty",0020666,5,0);
    node(log,"/lisa-state/newroot/dev/loop0",0060600,7,0);
    node(log,"/lisa-state/newroot/dev/loop-control",0020600,10,237);
    directory(log,"/lisa-state/newroot/dev/shm",01777);
    directory(log,"/lisa-state/newroot/dev/pts",0755);
    mount_fs("devpts","/lisa-state/newroot/dev/pts","devpts",0,0);

    need(log,"mount-safe-runlevels",mount_fs("tmpfs","/lisa-state/newroot/etc/runlevels","tmpfs",6,"mode=0755"));
    directory(log,"/lisa-state/newroot/etc/runlevels/sysinit",0755);
    directory(log,"/lisa-state/newroot/etc/runlevels/boot",0755);
    directory(log,"/lisa-state/newroot/etc/runlevels/default",0755);
    directory(log,"/lisa-state/newroot/etc/runlevels/shutdown",0755);
    need(log,"link-hostname",S(36,P("/etc/init.d/hostname"),CWD,
        P("/lisa-state/newroot/etc/runlevels/boot/hostname"),0));
    put_text(log,"/lisa-state/newroot/etc/fstab","# Read-only microSD, with volatile root overlay.\n");
    put_text(log,"/lisa-state/newroot/etc/hostname","lisa-nura\n");
    put_text(log,"/lisa-state/newroot/etc/inittab",
        "::sysinit:/run/lisa/openrc\n"
        "::once:/run/lisa/publish /run/lisa/proof.img /boot/lisa-native-boot-v1.log BOOT\n");
    directory(log,"/lisa-state/newroot/run/lisa",0755);
    directory(log,"/lisa-state/newroot/run/lisa/bin",0755);
    copy_file(log,"/lisa/busybox","/lisa-state/newroot/run/lisa/bin/busybox",0755);
    copy_file(log,"/lisa/openrc","/lisa-state/newroot/run/lisa/openrc",0755);
    copy_file(log,"/lisa/publish","/lisa-state/newroot/run/lisa/publish",0755);
    copy_file(log,"/lisa/proof.img","/lisa-state/newroot/run/lisa/proof.img",0644);
    copy_file(log,"/lisa/return","/lisa-state/newroot/run/lisa/return",0755);
    copy_file(log,"/lisa/modetest","/lisa-state/newroot/run/lisa/modetest",0755);
    copy_file(log,"/lisa/display","/lisa-state/newroot/run/lisa/display",0755);
    copy_file(log,"/lisa/desktop","/lisa-state/newroot/run/lisa/desktop",0755);
    copy_file(log,"/lisa/touch-refresh","/lisa-state/newroot/run/lisa/touch-refresh",0755);
    copy_file(log,"/lisa/weston.tar.gz","/lisa-state/newroot/run/lisa/weston.tar.gz",0644);
    directory(log,"/lisa-state/newroot/run/lisa/firmware",0755);
    copy_file(log,"/lisa/goodix_gt9897t_cfg_k9d.bin","/lisa-state/newroot/run/lisa/firmware/goodix_gt9897t_cfg_k9d.bin",0644);
    copy_file(log,"/lisa/goodix_gt9897t_cfg_k9d_csot.bin","/lisa-state/newroot/run/lisa/firmware/goodix_gt9897t_cfg_k9d_csot.bin",0644);
    copy_file(log,"/lisa/unique-plane-formats.so","/lisa-state/newroot/run/lisa/unique-plane-formats.so",0644);
    copy_file(log,"/lisa/edge-launch","/lisa-state/newroot/run/lisa/edge-launch",0755);
    copy_file(log,"/lisa/edge-probes","/lisa-state/newroot/run/lisa/edge-probes",0755);
    copy_file(log,"/lisa/edge-runtime.tar.gz","/lisa-state/newroot/run/lisa/edge-runtime.tar.gz",0644);
    copy_file(log,"/lisa/edge-wifi.tar.gz","/lisa-state/newroot/run/lisa/edge-wifi.tar.gz",0644);
    copy_file(log,"/lisa/oci-modules.tar.gz","/lisa-state/newroot/run/lisa/oci-modules.tar.gz",0644);
    copy_file(log,"/lisa/oci-services","/lisa-state/newroot/run/lisa/oci-services",0755);
    copy_file(log,"/lisa/docker-probe","/lisa-state/newroot/run/lisa/docker-probe",0755);
    log_text(log,"stage=SWITCH_ROOT_EXEC\n");
    S(SYS_FSYNC,log,0,0,0);
    long status=S(221,P("/lisa/busybox"),P(argv),P(envp),0);
    stage_error(log,"exec-switch-root",status);
}

void _start(void)
{
    static const char root[] = "/lisa-state/root";
    static const char boot[] = "/lisa-state/boot";
    static const char p1[] = "/lisa-state/sd-boot";
    static const char p2[] = "/lisa-state/sd-root";
    static const unsigned char boot_uuid[16] = {0xa2,0x22,0xe4,0x4b,0x8d,0xd7,0x44,0x1c,0x9f,0xdd,0xfc,0x02,0x53,0xb9,0xad,0x61};
    static const unsigned char root_uuid[16] = {0xc5,0x10,0x19,0x0a,0xc6,0x35,0x40,0xe0,0x94,0xb3,0xd5,0x07,0x3f,0x4e,0x8c,0x1e};
    unsigned flags = MS_NODEV | MS_NOSUID | MS_NOEXEC;
    char txt[512];

    S(SYS_MKDIRAT, CWD, P("/sys"), 0755, 0);
    if (mount_fs("sysfs", "/sys", "sysfs", 0, 0) < 0) back_to_fastboot(3);
    S(SYS_MKDIRAT, CWD, P("/proc"), 0755, 0);
    mount_fs("proc", "/proc", "proc", 0, 0);
    S(SYS_MKDIRAT, CWD, P("/lisa-state"), 0755, 0);
    S(SYS_MKDIRAT, CWD, P(root), 0755, 0);
    S(SYS_MKDIRAT, CWD, P(boot), 0755, 0);

    int ready=0;
    for (int i=0; i<35; ++i) {
        if (read_file("/sys/class/block/mmcblk1/device/type", txt, sizeof(txt)) >= 2 &&
            txt[0]=='S' && txt[1]=='D') {
            make_block("/sys/class/block/mmcblk1p1/dev",p1);
            make_block("/sys/class/block/mmcblk1p2/dev",p2);
            if (matches_uuid(p1,boot_uuid) && matches_uuid(p2,root_uuid)) { ready=1; break; }
        }
        sleep_seconds(1);
    }
    if (!ready) back_to_fastboot(20);
    if (mount_fs(p1, boot, "ext4", flags, 0) < 0) back_to_fastboot(30);

    long fd = S(SYS_OPENAT, CWD, P("/lisa-state/boot/lisa-native-boot-v1.log"), O_WRONLY|O_CREAT|O_TRUNC, 0644);
    if (fd < 0) back_to_fastboot(35);
    log_text(fd, "stage=ARM64_PID1_SD_UUID_VERIFIED\n");
    log_text(fd, "root_uuid=c510190a-c635-40e0-94b3-d5073f4e8c1e\n");
    long n = read_file("/proc/sys/kernel/random/boot_id", txt, sizeof(txt));
    if (n > 0) { log_text(fd,"boot_id="); S(SYS_WRITE,fd,P(txt),n,0); }
    long rc = mount_fs(p2, root, "ext4", flags|MS_RDONLY, "noload");
    log_text(fd,"root_mount_rc=");
    log_number(fd,rc);
    if (!rc) {
        log_text(fd,"stage=SD_ROOT_MOUNTED_RO\n");
        n = read_file("/lisa-state/root/usr/lib/os-release",txt,sizeof(txt));
        if (n>0) S(SYS_WRITE,fd,P(txt),n,0);
        n = read_file("/lisa-state/root/etc/inittab",txt,32);
        if (n>0) log_text(fd,"Nura_inittab=readable\n");
        boot_nura(fd,root,boot);
    }
    S(SYS_FSYNC,fd,0,0,0);
    S(SYS_CLOSE,fd,0,0,0);
    S(SYS_UMOUNT,P(boot),0,0,0);
    back_to_fastboot(7);
}
