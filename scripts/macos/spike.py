"""Temporary: can a profile hide the serial number."""
import os, subprocess
for r in ["", "(deny iokit-get-properties)", '(deny iokit-get-properties (iokit-property "IOPlatformSerialNumber"))',
          '(deny iokit-get-properties (iokit-property-regex #".*"))', "(deny mach-kernel-endpoint)", "(deny iokit-open-service)",
          "(deny mach-host-special-port-get)", "(deny syscall-mig (kernel-mig-routine io_registry_entry_get_properties_bin))",
          "(deny syscall-mig (kernel-mig-routine io_registry_entry_get_properties_bin io_registry_entry_get_properties_bin_buf io_registry_entry_get_property_bin io_registry_entry_get_property_bin_buf io_registry_entry_get_property_bytes io_registry_entry_get_property io_registry_entry_get_properties))"]:
    p = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)" + r, "/usr/sbin/ioreg", "-l", "-d", "2"], capture_output=True)
    c = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)" + r, "/usr/bin/curl", "-s", "-o", "/dev/null", "https://pypi.org/"], capture_output=True)
    print("SERIAL", r[:90], "=>", b"IOPlatformSerialNumber" in p.stdout, len(p.stdout), p.returncode, p.stderr[-120:], "curl", c.returncode, flush=True)
