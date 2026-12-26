# 第三方元件與授權（初稿，不完整）

**範圍與限制**：本清單依建置腳本整理。版本與授權**尚未**與映像內的套件資料庫逐一核對，相依函式庫也未列全；
授權欄是各上游專案的一般授權。對外交付任何映像前必須補齊並核對。目前不提供映像下載、不販售。

## GPL／LGPL 元件（交付時須提供對應原始碼）

| 元件 | 授權 | 原始碼來源 |
|---|---|---|
| Linux 核心 5.4.242（含 cnss2、icnss2、顯示、觸控等模組） | GPL-2.0 | LineageOS 20 的 lisa 核心樹，commit `d42d2eb6c86cb15d7d42ec088c6e159ac51de3b2`（下載網址待補）；設定 `lisa-oci-kernel.config`、`lisa-limits-kernel.config` |
| BusyBox（Magisk 版與 Alpine 版） | GPL-2.0 | Magisk 專案、Alpine aports |
| iptables | GPL-2.0 | netfilter.org、Alpine aports |
| kmod | GPL-2.0／LGPL-2.1 | Alpine aports |
| e2fsprogs（若映像含有） | GPL-2.0／LGPL-2.0 | Alpine aports |
| GTK 3 | LGPL-2.1+ | gnome.org、Alpine aports |
| cairo | LGPL-2.1 或 MPL-1.1 | cairographics.org、Alpine aports |
| libqrencode | LGPL-2.1+ | Alpine aports |
| 文泉驛正黑體 | GPL-2.0（含字型嵌入例外） | wenq.org |

qcacld-3.0 Wi-Fi 驅動（`wlan.ko`）的原始碼在上述核心樹內，授權以各檔案標頭為準。

## 其他開源元件

| 元件 | 授權 |
|---|---|
| Docker Engine、CLI、docker-proxy | Apache-2.0 |
| containerd、runc | Apache-2.0 |
| tini（docker-init） | MIT |
| Python | PSF License |
| OpenSSL | Apache-2.0 |
| Dropbear | MIT 型 |
| wpa_supplicant | BSD-3-Clause |
| iw | ISC |
| Weston、libdrm（modetest） | MIT |
| musl | MIT |
| DejaVu 字型 | Bitstream Vera 型 |
| Alpine Linux／postmarketOS 其他套件 | 各套件不同，待逐一列出 |

## 專有韌體與檔案（散布權未確認）

- Wi-Fi／IPA 韌體：`wpss.*`、`yupik_ipa_fws.*`
- Wi-Fi 板級資料與設定：`bdwlan.elf`、`bd_k9dgl.elf`、`regdb.bin`、`regdb_xiaomi.bin`、`qdss_trace_config.cfg`、`WCNSS_qcom_cfg.ini`
- 觸控韌體設定：`goodix_gt9897t_cfg_k9d.bin`、`goodix_gt9897t_cfg_k9d_csot.bin`
- 映像以小米原廠 14.0.5 的 `boot.img` 重新打包，保留其中的原廠內容。

## 不在映像內、由使用者自行取得

- Docker Compose 外掛（Apache-2.0）
- 使用者部署的容器映像（例如 Tailscale）
