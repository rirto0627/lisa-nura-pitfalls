# lisa-nura-pitfalls

在 Xiaomi 11 Lite 5G NE（`lisa`）上，從 microSD 跑原生 Linux（postmarketOS/Alpine, ARM64）的開發踩坑紀錄。

- [2026-12-21：把手機變成能跑 Docker 的 Linux 節點——一路踩過的坑](posts/2026-12-21-lisa-nura-pitfalls.md)
- [2026-12-23：從「插著電腦才能開」到獨立開機的小伺服器](posts/2026-12-23-standalone-server.md)
- [2026-12-23：讓手機伺服器撐得住——服務自動恢復與遠端存取](posts/2026-12-23-keeping-it-alive.md)
- [2026-12-27：Docker 管理與反向代理——第二階段踩坑](posts/2026-12-27-docker-and-reverse-proxy.md)
- [原始碼：系統與介面](src/README.md)
- [附：開發環境的 Claude Code 提示稽核](audit/prompt-audit.md)

> 第一篇全程只用 `fastboot boot`，不刷寫手機內部分區。第二篇為了獨立開機，改寫了內部分區，有變磚與資料遺失風險。

## 授權

本 repo 自行撰寫的程式與文章採用 [MIT 授權](LICENSE)。`src/lisa-limits-kernel.config` 與 `src/lisa-oci-kernel.config` 衍生自 Linux 核心的建置設定，建置時用到的核心、韌體與第三方工具各依其原本授權。
`audit/` 內引用的第三方技能內容依其原本授權。
