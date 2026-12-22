#!/bin/sh
set -eu
bb=/run/lisa/bin/busybox
proof=$1
log=$2
stage=$3
action=prepare-proof

failure() {
    rc=$?
    trap - EXIT
    printf 'USB_proof_failure=%s at %s\n' "$rc" "$action" >>"$log"
    "$bb" sync
}
trap failure EXIT
"$bb" head -c 16384 "$log" | "$bb" dd of="$proof" bs=512 seek=60 conv=notrunc status=none
"$bb" sync

action=configfs
cfg=/sys/kernel/config
"$bb" mkdir -p "$cfg"
"$bb" mount -t configfs configfs "$cfg" || [ -d "$cfg/usb_gadget" ]
action=usb-role
role=/sys/class/usb_role/a600000.ssusb-role-switch/role
if [ -w "$role" ] && [ "$("$bb" cat "$role")" != device ]; then
    echo device >"$role" || true
fi
action=create-gadget
gadget="$cfg/usb_gadget/lisa_proof"
"$bb" mkdir -p "$gadget"
echo 0x0525 >"$gadget/idVendor"
echo 0xa4aa >"$gadget/idProduct"
echo 0xEF >"$gadget/bDeviceClass"; echo 0x02 >"$gadget/bDeviceSubClass"; echo 0x01 >"$gadget/bDeviceProtocol"
echo 0x0200 >"$gadget/bcdUSB"
"$bb" mkdir -p "$gadget/strings/0x409" "$gadget/configs/c.1/strings/0x409"
echo LISA-NURA-PROOF >"$gadget/strings/0x409/serialnumber"
echo 'lisa Linux' >"$gadget/strings/0x409/manufacturer"
echo "lisa Linux proof $stage" >"$gadget/strings/0x409/product"
echo 'Read-only boot evidence' >"$gadget/configs/c.1/strings/0x409/configuration"
action=add-usb-network
# backup path that works without Wi-Fi: SSH and web on 169.254.42.1 (the PC self-assigns a link-local address)
if "$bb" mkdir "$gadget/functions/ncm.usb0" && "$bb" ln -s "$gadget/functions/ncm.usb0" "$gadget/configs/c.1/ncm.usb0"; then
    printf 'usb_network=ncm\n' >>"$log"
else
    printf 'usb_network=unavailable\n' >>"$log"
fi
action=add-read-only-lun
"$bb" mkdir -p "$gadget/functions/mass_storage.proof"
lun="$gadget/functions/mass_storage.proof/lun.0"
echo 1 >"$lun/ro"
echo 1 >"$lun/removable"
echo "$proof" >"$lun/file"
input=/usr/share/lisa-oci/wifi-input.img
if [ -f "$input" ] && [ ! -e /usr/share/lisa-oci/wifi-private.conf ]; then
    "$bb" mkdir -p "$gadget/functions/mass_storage.proof/lun.1"
    input_lun="$gadget/functions/mass_storage.proof/lun.1"
    echo 0 >"$input_lun/ro"
    echo 1 >"$input_lun/removable"
    echo "$input" >"$input_lun/file"
fi
"$bb" ln -s "$gadget/functions/mass_storage.proof" "$gadget/configs/c.1/mass_storage.proof"
action=bind-udc
for retry in 1 2 3 4 5 6; do
    if [ -e /sys/class/udc/a600000.dwc3 ] && echo a600000.dwc3 >"$gadget/UDC"; then
        printf 'USB_proof_bound=a600000.dwc3\n' >>"$log"
        "$bb" ifconfig usb0 169.254.42.1 netmask 255.255.0.0 up && printf 'usb_address=169.254.42.1\n' >>"$log"
        /run/lisa/touch-refresh "$proof" "$gadget" </dev/null >/dev/null 2>&1 &
        "$bb" sync
        trap - EXIT
        exit 0
    fi
    "$bb" sleep 2
done
exit 1
