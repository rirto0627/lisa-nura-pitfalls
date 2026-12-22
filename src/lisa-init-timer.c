/* ARM64 Linux syscall ABI: nanosleep = 101, reboot = 142. */
static long sys(long number, long a, long b, long c, long d)
{
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x8 __asm__("x8") = number;

    __asm__ volatile("svc 0"
                     : "+r"(x0)
                     : "r"(x1), "r"(x2), "r"(x3), "r"(x8)
                     : "memory");
    return x0;
}

void _start(void)
{
    const long delay[] = {2, 0};
    static const char target[] = "bootloader";

    for (;;) {
        sys(101, (long) delay, 0, 0, 0);
        sys(142, 0xfee1dead, 672274793, 0xa1b2c3d4, (long) target);
    }
}
