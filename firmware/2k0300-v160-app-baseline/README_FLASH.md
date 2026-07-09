# 2K0300 99PI WiFi OpenWrt v160 应用开发基准刷机包

## 0. 适用环境

本包适用于龙芯 2K0300 久久派 WiFi 开发板，当前验证环境如下：

- 板端启动固件：U-Boot 2024.04，新世界 SOC。
- U-Boot 需支持 FIT `bootm`、TFTP、eMMC `mmc dev 0` 和 ext4 `ext4load`。
- 串口：`/dev/ttyUSB0`，115200 baud，推荐 `picocom --noreset -b 115200 --flow n /dev/ttyUSB0`。
- 主机 TFTP 地址：`192.0.2.20`。
- 开发板 U-Boot 网络变量建议：`ipaddr=192.0.2.10`、`serverip=192.0.2.20`、`gatewayip=192.0.2.1`、`netmask=255.255.255.0`。
- 已验证 FIT 加载地址：`0x9000000006700000`。
- U-Boot `bootargs` 不可靠，本包内核命令行已编入：`console=ttyS0,115200 earlycon root=/dev/mmcblk0p2 rootwait rw`。
- 推荐保留 TFTP 回退镜像：`openwrt-6.12-99pi-fit-uImage-v158-eth-phy-gbit-cleanup`，sha256 `9f89ee9b8da57eb241ed23ecbeb02b9a4fea708a766cc8a56ad56f48a9ea859c`。

## 1. 包内容

- `images/v160.itb`：eMMC 启动用非 initramfs FIT，U-Boot 放到 p1 的 `/boot/openwrt/v160.itb` 后加载。
- `images/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz`：推荐刷入的 ext4 rootfs，包含 LuCI 温度单位 `°C` 和首次启动 `conloglevel=4`。
- `images/openwrt-2k0300-99pi-v160-rootfs-original.img.gz`：原始 v160 rootfs 备份，通常不用。
- `scripts/install-to-emmc-on-openwrt.sh`：可选板端安装脚本，默认拒绝执行，需显式确认才会清 eMMC。
- `scripts/apply-runtime-hotfixes.sh`：如果刷了原始 rootfs，可在板端补 LuCI 温度单位和串口日志等级。
- `SHA256SUMS`：全部文件校验。

## 2. 重要警告

该刷机方案会清除 eMMC 用户区上的原系统和分区表。不要写 `/dev/mmcblk0boot0` 或 `/dev/mmcblk0boot1`。刷机前请先完整备份 eMMC。

目标分区布局：

```text
/dev/mmcblk0p1  256MiB ext4  label OWRTBOOT  /boot/openwrt/v160.itb
/dev/mmcblk0p2  剩余空间 ext4  OpenWrt rootfs/overlay
```

## 3. 准备 TFTP

把 `images/v160.itb` 和推荐 rootfs 放到 TFTP 目录，示例：

```sh
sudo cp images/v160.itb <tftp-root>/v160.itb
sudo cp images/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz <tftp-root>/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz
sudo chmod 0644 <tftp-root>/v160.itb <tftp-root>/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz
sha256sum -c SHA256SUMS
```

## 4. 串口进入 U-Boot

```sh
picocom --noreset -b 115200 --flow n /dev/ttyUSB0
```

上电或复位后打断启动，进入 `SOC#`。

## 5. 临时启动 OpenWrt

如果板上已有可用 OpenWrt/initramfs，可跳过本节。否则用保留的 v158 TFTP initramfs 临时启动，再从 OpenWrt shell 安装到 eMMC。

U-Boot 示例：

```text
setenv ipaddr 192.0.2.10
setenv serverip 192.0.2.20
setenv gatewayip 192.0.2.1
setenv netmask 255.255.255.0
setenv autostart no
tftpboot 0x9000000006700000 openwrt-6.12-99pi-fit-uImage-v158-eth-phy-gbit-cleanup
iminfo 0x9000000006700000
bootm 0x9000000006700000
```

## 6. 从临时 OpenWrt 安装到 eMMC

确认网络通主机后，在板端下载文件：

```sh
cd /tmp
wget http://192.0.2.20:8000/v160.itb
wget http://192.0.2.20:8000/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz
```

也可以用 TFTP/SSH/SCP 传到 `/tmp`。

执行安装脚本前再次确认备份已经完成。脚本默认不会执行清盘，必须显式确认：

```sh
sh /tmp/install-to-emmc-on-openwrt.sh
CONFIRM_ERASE_EMMC=YES_ERASE_MMCBLK0 \
  FIT_SRC=/tmp/v160.itb \
  ROOTFS_GZ=/tmp/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz \
  sh /tmp/install-to-emmc-on-openwrt.sh
```

手工安装等价步骤：

```sh
sfdisk /dev/mmcblk0 <<'PARTITIONS'
label: dos
unit: sectors

/dev/mmcblk0p1 : start=2048, size=524288, type=83
/dev/mmcblk0p2 : start=526336, type=83
PARTITIONS
partprobe /dev/mmcblk0 || true
mkfs.ext4 -F -L OWRTBOOT /dev/mmcblk0p1
mkdir -p /mnt/owrtboot
mount /dev/mmcblk0p1 /mnt/owrtboot
mkdir -p /mnt/owrtboot/boot/openwrt
cp /tmp/v160.itb /mnt/owrtboot/boot/openwrt/v160.itb
sha256sum /mnt/owrtboot/boot/openwrt/v160.itb > /mnt/owrtboot/boot/openwrt/v160.itb.sha256
sync
umount /mnt/owrtboot
gzip -dc /tmp/openwrt-2k0300-99pi-v160-app-baseline-rootfs.img.gz | dd of=/dev/mmcblk0p2 bs=4M conv=fsync status=progress
e2fsck -f -y /dev/mmcblk0p2
resize2fs /dev/mmcblk0p2
sync
```

## 7. 设置 U-Boot 从 eMMC 启动

回到 U-Boot，先临时启动：

```text
setenv owrt_emmc_v160 'mmc dev 0; ext4load mmc 0:1 0x9000000006700000 /boot/openwrt/v160.itb; iminfo 0x9000000006700000; bootm ${fileaddr}'
run owrt_emmc_v160
```

确认成功进入 OpenWrt 后，再保存默认启动项：

```text
setenv bootcmd 'run owrt_emmc_v160'
saveenv
```

建议继续保留 `owrt_tftp_v158`，不要覆盖 TFTP 回退宏。

## 8. 首启验证

进入 OpenWrt 后执行：

```sh
cat /proc/cmdline
findmnt /
grep ' / ' /proc/mounts
uci get system.@system[0].conloglevel
cat /www/luci-static/resources/view/status/include/10_system.js | grep '%.1f °C'
ifstatus lan
ifstatus lan_rescue
ip -4 addr show br-lan
ethtool eth0
iwinfo phy0-ap0 info
cat /sys/kernel/debug/mmc1/ios
cat /sys/class/thermal/thermal_zone0/temp
```

预期关键点：

- `/proc/cmdline` 包含 `root=/dev/mmcblk0p2 rootwait rw`。
- `/` 来自 ext4 rootfs，不是 initramfs。
- LuCI 可通过 `http://192.0.2.10/` 访问，温度单位显示为 `°C`。
- `lan` 通常从上级 DHCP 获取 `192.0.2.10/24`，`lan_rescue` 为 `192.0.2.2/24`。
- `eth0` 为 `1000Mb/s Full`。
- AP 保持 channel 36 HE80，SDIO 保持 SDR50。

## 9. 回退

如果 v160 eMMC 首启失败，回到 U-Boot 后优先执行保留回退：

```text
run owrt_tftp_v158
```

或者手动 TFTP 启动 v158 initramfs。不要随机改写 eMMC boot0/boot1。
