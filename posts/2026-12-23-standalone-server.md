# 從「插著電腦才能開」到獨立開機的小伺服器：第二輪踩坑

[上一篇](2026-12-21-lisa-nura-pitfalls.md)的做法是 `fastboot boot`：Linux 只在 RAM 裡，拔掉電腦就回不來。這一篇把它變成插電就能自己開機的主機：手機螢幕是 2×2 加中央圓鈕的狀態面板，外部用 HTTPS 網頁部署容器、監看其他主機。

代價先講清楚：**這次刷寫了 `boot_a`、改寫了 `vbmeta_a`、清掉了整個 `userdata`、還改了分割表。** 上一篇「不留痕跡」的原則到此為止。這些步驟做錯可能讓手機開不了機，請不要照抄指令。

## 坑 1：原廠的 `vbmeta_a` 本來就是壞的

自製核心要能開機，得關閉該槽位的驗證。結果 `fastboot --disable-verity --disable-verification flash vbmeta_a` 回報 `Failed to find AVB_MAGIC`：刷寫前備份的那份 `vbmeta_a`，開頭是 `AVE0` 而不是 `AVB0`。改用 `b` 槽位的 `vbmeta` 當基底才成功。

教訓：備份要檢查內容，不只確認檔案存在。一份本來就壞的備份，還原回去也開不了機。

## 坑 2：`/run` 掛了 `nodev`

我把區塊裝置節點建在 `/run` 底下，`mkfs.ext4` 回 `Permission denied while trying to determine filesystem size`，掛載回 `wrong fs type`。兩個訊息都沒提到 `nodev`。節點改建在 `/dev` 就好了。

## 坑 3：重新開機按鈕只停了服務

網頁按「重新開機」之後 Docker 停了，手機沒有重開。我用的是 Magisk 附的 busybox，它**沒有 `reboot` 這個 applet**。改用系統自己的 `/sbin/reboot`，並把失敗寫進事件紀錄。「按鈕有回應」不等於「動作完成」，要驗證 boot ID 真的變了。

## 坑 4：GTK 視窗裝飾需要圖示

面板啟動時直接 abort：`Failed to load .../image-missing.png`。精簡的映像沒有圖示載入器，而 GTK 的客戶端視窗裝飾會去讀圖示。全螢幕 kiosk 用不到標題列，`gtk_window_set_decorated(window, FALSE)` 就解決。

## 坑 5：改 Wi-Fi 的回應送不出去

網頁換 Wi-Fi，代理程式先切網路才回 HTTP，瀏覽器只看到逾時。改成先回應，一秒後再切換；30 秒內連不上就自動改回原本的網路。

## 坑 6：USB 網路被另一支腳本重設

手機同時當 USB 網卡和隨身碟，電腦不用設定就能用 `169.254.42.1` 連進來，是 Wi-Fi 壞掉時的後路。但觸控修正腳本會重新綁定 UDC，`usb0` 的位址跟著消失。重新綁定後要再設一次。

## 坑 7：microSD 一讀新分區，整張卡就沒反應

想把 Docker 資料放到 microSD 剩下的空間。新分區一讀，`e2fsck`、`dd`、`sync` 全部停在不可中斷等待（`D` 狀態），核心沒有任何 I/O 錯誤訊息。我懷疑是卡本身的問題，但沒有換卡驗證。刪掉分區後恢復正常。

## 坑 8：改用內部儲存

最後清除 `userdata`（約 224 GiB），格式化成 ext4 給 Docker 用（`overlay2`）。

- 清除前要知道：Android 的資料是加密的，Linux 端備份不出來；清掉之後，切回 Android 也不保證能用。
- UFS 的磁碟代號每次開機可能不同，要用 `PARTNAME=userdata` 找，不要寫死 `/dev/sdX`。
- 開機腳本只掛載帶指定標籤的分區，**永遠不自動格式化**。萬一別的系統動過它，寧可退回記憶體模式。

## 坑 9：開機七次就自己跳回 Android

A/B 手機的槽位沒被標記「開機成功」時，每次開機扣一次重試，扣完換另一槽。Android 會自己標記，自製系統不會。更麻煩的是 `userdata` 已經給了 Linux，跳回 Android 可能把資料格式化掉。

`fastboot set_active a` 可以補滿次數，但要接電腦。真正的解法是把分割表裡 `boot_a` 的 attribute bit 54 設起來：

1. 先把主要與備份兩份 GPT 存到電腦。
2. 在電腦上產生修改版，重算分割區陣列與表頭兩個 CRC32。每份只差 9 個位元組。
3. 先寫備份那份、讀回比對，一致才寫主要那份。
4. 開機三次，確認 `fastboot getvar slot-successful:a` 是 `yes`、重試次數不再減少。

兩個副作用：

- `fastboot set_active` 會清掉這個標記。
- 系統開不起來時**不會自動切回另一槽**，要按住音量下加電源進 FASTBOOT 手動處理。

## 結果

- 不接電腦可獨立開機，網頁重新開機約一分鐘回來。
- 網頁配對後可部署、啟停、刪除容器，監看其他主機，改亮度、語言、Wi-Fi。
- 重開機後容器、資料卷和映像都還在。

## 還不能當產品

沒有備份機制，沒做過強制斷電測試和長時間運轉測試，不能從網頁更新系統，沒有 VPN 遠端存取。核心是已停止維護的 5.4。刷寫 `boot_a` 是否保留成功標記也還沒測。
