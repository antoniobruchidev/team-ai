/* What a sandbox leaves open, on the macOS that this runs on. For test_mac_sandbox.py.
   list: every operation that its own profile compiler knows.  check FILE: those of FILE that are open to this process. */
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <regex.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
typedef void *(*compile_t)(const char *, void *, char **);
int sandbox_check(pid_t, const char *, int, ...);
int main(int n, char **a) {
  if (n > 2 && !strcmp(a[1], "check")) {
    FILE *f = fopen(a[2], "r"); char op[200];
    while (f && fgets(op, sizeof op, f)) { op[strcspn(op, "\n")] = 0; if (sandbox_check(getpid(), op, 0x40000000) == 0) puts(op); }
    return 0;
  }
  void *lib = dlopen("/usr/lib/libsandbox.1.dylib", RTLD_NOW);
  compile_t compile = (compile_t)dlsym(lib, "sandbox_compile_string");
  void *(*mk)(void) = (void *(*)(void))dlsym(lib, "sandbox_create_params");
  if (!compile || !mk) { fprintf(stderr, "no compiler\n"); return 1; }
  regex_t re; regcomp(&re, "^[a-z][a-z0-9-]+[*]?$", REG_EXTENDED | REG_NOSUB);
  for (uint32_t i = 0; i < _dyld_image_count(); i++) {
    if (!strstr(_dyld_get_image_name(i), "libsandbox")) continue;
    const struct mach_header_64 *h = (const void *)_dyld_get_image_header(i);
    const char *names[] = {"__cstring", "__const"};
    for (int k = 0; k < 2; k++) {
      unsigned long size = 0; char *s = (char *)getsectiondata(h, "__TEXT", names[k], &size);
      if (!s) continue;
      for (char *p = s; p < s + size; p += strnlen(p, s + size - p) + 1) {
        if (strlen(p) > 60 || regexec(&re, p, 0, 0, 0)) continue;
        char text[300]; char *err = 0;
        snprintf(text, sizeof text, "(version 1)(allow default)(deny %s)", p);
        if (compile(text, mk(), &err)) puts(p);
      }
    }
  }
}
