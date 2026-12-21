# 把手機變成能跑 Docker 的 Linux 節點——一路踩過的坑

> 裝置：Xiaomi 11 Lite 5G NE（`lisa`，Snapdragon 778G）　系統：postmarketOS/Alpine ARM64（microSD）　開機：只用 `fastboot boot`

這是一個純興趣專案：不碰 Android 內部分區，把手機當成「插卡就變 Linux 小伺服器」。下面是我實際走過的路，重點放在**坑**與**怎麼判斷出來的**，希望能幫到做類似事的人。

## 先講設計：怎麼做到「不留痕跡」

- 開機映像是 Magisk 重新打包過的原廠 `boot.img`（header v3），裡面塞了自訂 init、initramfs 與替換過的 kernel。
- 只用 `fastboot boot xxx.img`，映像只進 RAM，**斷電即還原**，Android 完全不會被改到。
- rootfs 放 microSD，**唯讀掛載 + RAM overlay**。
- 沒有 ADB、沒有 SSH，要看結果怎麼辦？我讓手機把日誌寫到一顆 USB 大量儲存裝置（`LISA_PROOF`），插在電腦上就是一個磁碟機裡的 `BOOT.LOG`。想回到 fastboot 只能實體按鍵（電源＋音量下）。

這個「只有一份日誌可看」的限制，決定了後面所有除錯方式：**每個假設都要變成一行日誌**。

## 坑 1：容器要有 CPU 配額與 swap 限制，原廠核心給不了

目標是 `docker run --cpus 0.25 --memory 64m --memory-swap 128m` 真的生效。原廠核心缺了關鍵選項，所以自己編：

- 來源用 LineageOS 的 `android_kernel_xiaomi_sm8350`（固定 commit），在 WSL 裡編。
- 打開 `CFS_BANDWIDTH`（CPU 配額）、`SWAP`、`MEMCG_SWAP`、`ZRAM`。
- **關掉 WALT**（高通排程器，和 CFS bandwidth 搭不起來）。
- cmdline 加 `cgroup_disable=pressure swapaccount=1`。
- 97 個模組要 **vermagic 完全吻合**，否則一個都載不起來。

驗證靠容器內讀 cgroup：`cpu.max=25000 100000`、`nr_throttled` 持續增加、5 秒忙迴圈只吃到約 25% CPU，才算真的有效，而不是「參數吃進去了」。

## 坑 2：明明核心支援，Docker 還是說「kernel does not support swap limit」

這是最費時的一個。核心、cgroup 都對，`docker info` 卻警告 swap 限制不支援。

追到 moby 原始碼才發現：cgroup v2 下，Docker 判斷 swap 限制是讀**daemon 自己所在 cgroup** 的 `memory.swap.max`（透過 `/proc/self/cgroup`）。我的 `dockerd` 跑在根 cgroup，根 cgroup 沒有這個檔案。

解法：讓 `dockerd` 跑在子 cgroup，並先在根的 `cgroup.subtree_control` 開啟 `+cpu +cpuset +io +memory +pids`。

然後我又踩了第二層：

```sh
# 錯：子 shell 裡的 $$ 是「父 shell」的 PID，dockerd 還是留在根 cgroup
( echo $$ > /sys/fs/cgroup/lisa-docker/cgroup.procs; exec dockerd ... ) &

# 對：用 /bin/sh -c 讓 $$ 是即將 exec 成 dockerd 的那個行程
/bin/sh -c 'echo $$ > /sys/fs/cgroup/lisa-docker/cgroup.procs; exec dockerd ...' &
```

用日誌驗證：`docker_dockerd_cgroup=0::/lisa-docker`、`memory.swap.max=67108864`，警告消失。

**教訓：看到「不支援」先別怪核心，去查執行環境自己判斷「支援」的那段程式碼。**

## 坑 3：Windows 寫的腳本在手機上變成 `not found`

手機上報 `docker-probe: not found`，rc=127，但檔案明明在。

原因：我在 Windows 用 Python `write_text` 產生腳本，換行變成 CRLF，shebang 變成 `#!/bin/sh\r`，系統去找一個叫 `sh\r` 的直譯器。

解法：一律用 `write_bytes` 或 `newline="\n"` 輸出。順帶一提，Windows 預設編碼是 cp950，讀 UTF-8 的 C 檔會噴 `UnicodeDecodeError`，要明確傳 `encoding="utf8"`。

另外 Git Bash 會把 `/mnt/...` 當成 Windows 路徑改寫，呼叫 `wsl.exe` 前要 `export MSYS_NO_PATHCONV=1`。

## 坑 4：Wi-Fi「掃得到卻連不上」，結果是我自己把 SSID 切錯

這個坑最丟臉，也最值得記下來。

症狀：`SCANNING` → association failed，換了好幾輪。我花了大量時間往「區域碼」方向查：

- 高通 qca6750 是 self-managed regdomain，`iw reg set TW` 完全沒用，韌體鎖定 24 個頻道。
- WPSS 要靠 `/sys/kernel/icnss/wpss_boot` 手動拉起來。

這些都是真的，**但跟問題無關**。

最後靠加診斷才破案：記錄各頻段掃描統計、對目標 SSID 做 directed scan、並（經使用者同意，且事後刪除）列出完整 AP 清單，發現目標熱點就在 2447 MHz、訊號 −30 dBm，非常強。

真正的原因：使用者貼給我的是

```
SSID:xxx Wi-Fi
password:...
```

我用 `\S+` 取 SSID，**SSID 中間有空白，被我截成前半段**。

**教訓：**
1. 有空白的 SSID 一定要整行讀取。
2. 「掃得到、連不上」先確認你送去的名稱和 BSS 清單裡的**逐字相同**，再去懷疑韌體與法規。
3. 診斷日誌要有「看到了多少、看到的是不是我要的」這種**對照式**輸出，不要只寫 pass/fail。
4. 會洩漏鄰居 SSID 的診斷用完就刪，原始碼裡的那行也要拿掉。

## 坑 5：Dashboard 只顯示預設訊息

介面一開始只會顯示「Waiting for…」這類預設文字。原因是容器資料根本沒人寫給它。

做法：以 root 跑的探針每 3 秒把 `docker ps / stats / inspect` 的結果寫成 `/run/lisa/edge/workloads.status`，GTK3 Wayland 介面（以 UID 65534 的非特權帳號執行）只**讀檔**。這樣：

- 介面崩潰不會影響 Docker。
- 特權與非特權分得很清楚。
- 日誌與畫面用同一份狀態檔，驗證時兩邊對得起來。

## 坑 6：橫向 UI——旋轉方向靠猜，驗證靠日誌

Weston 輸出加 `transform=rotate-90`，方向是猜的（猜錯就改 `rotate-270`）。介面改成：

- 首頁 4 個方塊按鈕，點入子頁，左上「‹ Home」返回。
- 子頁內左右滑動切換頁面（水平位移 ≥150 px 且 ≥ 2 倍垂直位移，只吃觸控）。

沒有螢幕截圖可用，所以每個互動都印一行：`dashboard_touch=enter|page|exit-to-home`、`dashboard_touch=swipe left dx=-216`。實機測試後比對日誌，確認不是「看起來可以」，而是「事件真的發生」。

## 結果

| 項目 | 結果 |
|---|---|
| CPU 配額（0.25 核） | 通過：約 25% 使用率，持續被節流 |
| swap 限制（64M + 64M） | 通過：`memory.swap.max=67108864` |
| 容器 DNS / HTTP 對外 | 通過 |
| Wi-Fi（DHCP / 閘道 / DNS） | 通過（SSID 修正後） |
| 橫向觸控 UI | 實機通過 |

## 給想做類似事的人：踩坑清單

1. 沒有 ADB 的環境，先做「日誌通道」，再做功能。
2. 每個假設寫成一行可 grep 的日誌。
3. 「不支援」先去讀判斷程式碼，不要先改核心。
4. 跨平台產生的腳本檢查換行（CRLF）。
5. 使用者提供的字串別自己切，特別是 SSID。
6. 診斷資料要含個資（鄰居 SSID、密碼）時：先徵得同意、只暫存、用完刪。
7. 全程 `fastboot boot`，永遠留一條路回原廠系統。

## 還沒測的

斷線重連、長時間穩定性、外部 registry 拉映像與 Compose、重開機後設定保存、容器內 HTTPS。下一步是加上設定頁（語言、亮度）與可點選切換的連接埠／拓樸／容器／儲存圖表。

## 後記：加上設定頁與中文介面又踩到的三個小坑

1. **中文顯示成方框**：映像裡只有 DejaVu 字型，沒有 CJK 字。補一個 `font-wqy-zenhei`（約 16 MB）並讓 Pango 自動 fallback 即可。繪圖不要用 cairo 的 toy text API，它不會 fallback，要用 Pango。
2. **非特權介面怎麼調亮度**：介面以 UID 65534 執行，不能寫 `/sys/class/backlight`。做法是介面寫一個檔案到自己的家目錄，root 端的小迴圈每秒讀取並套用，兩邊權限分開。
3. **`actual_brightness` 在這顆面板驅動上永遠讀回 0**：別拿它驗證亮度，直接用眼睛看。另外，拖滑桿時橫向位移很容易被「左右滑換頁」手勢吃掉，要先判斷手勢起點是否在滑桿範圍內。

## 後記二：SSH、遠端回 fastboot、設定持久化，以及幾個更荒謬的坑

1. **SSH 連不上其實是網段問題**：電腦只有有線網路時，手機連的 Wi-Fi 不一定和電腦同網段。確認同網段後，掃區網 22 埠、讀 SSH banner（`dropbear`）就能找到手機，不用猜 IP。
2. **主機金鑰每次開機都變**：dropbear 的金鑰放在 RAM，下次開機指紋不同。自己的裝置可關掉嚴格檢查，或把固定金鑰燒進映像。
3. **遠端指令讀不到環境變數**：`ssh host cmd` 不會載入 `.profile`，所以 `docker` 找不到 socket。用 `sh -lc` 或明確設 `DOCKER_HOST`。
4. **手機時鐘每次開機都是 1970 年**：`docker pull` 報 `x509: certificate has expired or is not yet valid`，其實是對時問題。校時後就能拉外部映像。
5. **遠端回 fastboot**：核心支援 `reboot(RESTART2, "bootloader")`，寫一個極小的 C 程式呼叫它，包成 `lisa-fastboot`，SSH 一行就能回到 fastboot，終於不用再按實體按鍵。
6. **左右滑只在某些頁面失效**：含 `GtkScrolledWindow` 的頁面會搶觸控。解法是在橫向位移超過門檻時主動 `CLAIMED` 這個手勢。想在最外層用 `captured-event` 監看觸控在這個環境收不到，這條路走不通。
7. **設定要存哪裡**：rootfs 是唯讀、`/run` 是 RAM。但 microSD 的 boot 分區本來就可寫（開機日誌就寫在那），把設定存在那裡，開機時再套用即可。寫入要等值穩定幾秒再 `sync`，避免拖滑桿時狂寫。

## 後記三：開機自動對時

手機沒有電池供電的時鐘，每次開機都是 1970 年。解法是等 Wi-Fi 拿到 DHCP 租約後，用 busybox 的 `ntpd -n -q` 對時並重試。踩到的小坑：同一台機器上**不同來源的 busybox 功能不一樣**，Magisk 附的那份沒有 `ntpd`，Alpine 自己的 busybox 才有。校時後 `docker pull` 的 TLS 錯誤就消失了。

## 後記四：固定 SSH 主機金鑰，以及沒有螢幕也能看畫面的除錯法

- **固定主機金鑰**：金鑰不要燒進映像（映像會被分享），改成第一次開機時在手機上產生，存到 microSD 可寫的分區，之後每次載入。兩次開機指紋相同，就能用嚴格的主機檢查連線。
- **遠端看畫面**：沒有 adb 就自己做。GTK 程式收到 `SIGUSR1` 時，把自己的視窗用 `gtk_widget_draw` 畫到 cairo 圖像表面並存成 PNG，電腦用 SSH 拉回來看。比去碰 Weston 的截圖協定簡單得多。
- **PowerShell 5.1 的雷**：用管線把腳本送進 `ssh` 會多帶 UTF-8 BOM 與 CRLF，手機上就變成 `echo: not found`、`invalid number '1\r'`。解法是寫成 LF、無 BOM 的暫存檔，再用 `cmd /c "ssh ... < file"` 送。二進位檔（PNG）也要這樣取回，不能直接用 PowerShell 管線。

目前還沒做：文字大小與螢幕旋轉。
