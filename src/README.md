# Lisa Server 原始碼

跑在 Xiaomi 11 Lite 5G NE（`lisa`）上的系統與介面。背景與踩坑紀錄見 [posts/](../posts/)。

## 介面

| 檔案 | 內容 |
|---|---|
| `lisa-panel.c` | 手機面板（GTK3 + cairo/pango，2×2 加中央圓鈕） |
| `lisa-web.html` | 網頁主控台 |
| `lisa-agent.py` | HTTPS、配對、容器與 Compose 群組、映像更新與退回、反向代理（Traefik）、監看、事件（只用 Python 標準函式庫） |

## 系統

| 檔案 | 內容 |
|---|---|
| `lisa-init-oci.c`、`lisa-init-timer.c` | ramdisk 的 init 與回到 FASTBOOT 的小程式 |
| `lisa-oci-openrc.sh`、`lisa-oci-launch.sh`、`lisa-oci-services.sh` | 開機、服務啟動與看守、日誌保存 |
| `lisa-oci-probes.sh` | Wi-Fi、DHCP |
| `lisa-docker-probe.sh` | cgroup、資料分區、dockerd |
| `lisa-edge-publish.sh`、`lisa-oci-refresh.sh` | USB 網卡與隨身碟、觸控修正 |
| `lisa-mark-successful.sh` | 刷寫 `boot_a` 後補回開機成功標記（直接改 GPT，有風險） |
| `lisa-display-oci.sh`、`lisa-desktop-oci.sh`、`lisa-unique-plane-formats.*` | 螢幕與 Weston |

## 電腦端工具與文件

| 檔案 | 內容 |
|---|---|
| `lisa-manual.md` | 使用手冊（初稿，未驗證的功能有標示） |
| `lisa-backup.sh` | 加密備份與還原 |
| `lisa-push-app.sh`、`lisa-make-update.py` | 不刷寫就更新管理程式與網頁：SSH 推送、簽章更新檔 |
| `lisa-soak.sh` | 長時間、重開與斷電測試（尚未在手機上跑過） |
| `lisa-test.sh`、`lisa-test-agent.py`、`lisa-test-pc.sh` | 電腦上的測試；`lisa-test.sh` 需要 pmbootstrap chroot 裡的 busybox |
| `lisa-licenses.md` | 第三方元件與授權（初稿，不完整） |

## 建置與除錯

`lisa-*-build.sh`、`lisa-*-stage.sh`、`lisa-edge-prepare.sh`、`lisa-oci-delta.py`、`lisa-oci-modules.py` 是建置腳本；`lisa-limits-kernel.config` 與 `lisa-oci-kernel.config` 是核心設定（LineageOS `lisa` 核心，commit `d42d2eb6`）。`lisa-debug.ps1` 在 Windows 上找手機、截圖、看日誌。

## 這份程式碼不能直接建出映像

- 不含任何二進位：原廠 `boot.img`、Magisk 的 `magiskboot` 與 busybox、Wi-Fi 與觸控韌體、Weston 套件、核心原始碼都要自己準備。
- 建置腳本假設我的目錄配置（`/opt/lisa-build` 下的 pmbootstrap chroot）。公開版本把寫死的本機路徑改成相對路徑與 `LISA_BASE`，**改過之後沒有重新建置驗證過**。
- 要 SSH 進去，需自行把公鑰放到 runtime 的 `/usr/share/lisa-oci/authorized_keys`。
- Wi-Fi 設定放在 microSD 的 `/boot/lisa-settings/wifi-private.conf`，不進映像。

刷寫手機有變磚與資料遺失風險。
