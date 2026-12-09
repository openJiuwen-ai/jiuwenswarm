---
id: B_20261201_1615_browser-download-filename
title: 内置浏览器下载记录显示实际保存名
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/channels/desktop/electron
files:
  - jiuwenswarm/channels/desktop/electron/browser_downloads.cjs
  - tests/electron/browser_downloads.test.cjs
designs: []
design_note: 修正现有下载记录的名称展示，沿用 Electron 保存路径和下载记录 IPC 契约。
---

# 内置浏览器下载记录显示实际保存名

## 现象与影响

两次下载 `report.txt` 后，磁盘保存为 `report.txt` 和 `report (1).txt`，下载面板的两条记录却都显示 `report.txt`，用户难以确定要打开哪一份文件。复现环境和截图见 [Issue #7574](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7574)。

## 根因与修复

`will-download` 以 Electron 的 `DownloadItem.getFilename()` 填充记录名。下载完成时，`syncRecordProgress()` 获取最终保存路径，下载面板继续使用列表返回的 `filename`。Electron 允许原始文件名与保存名不同。 [Electron DownloadItem](https://www.electronjs.org/docs/latest/api/download-item#downloaditemgetfilename)

在现有 `list()` 中，已完成且有保存路径的记录用该路径的 basename 作为显示名。面板主动读取和进度推送都使用这一列表，已保存的历史同样生效。下载中、取消或中断的记录继续显示原始名称，空路径继续使用已有名称。打开文件与在文件夹中定位仍取记录的保存路径。

## 验证

- Windows 10 22H2，WorkSwarm 0.2.9 的 Electron 43.7.6 与原版下载面板组成隔离复现环境。以同一名称请求两次真实下载，独立检查两份文件名和文件内容。安装版及未修复的 `develop@751165ccc` 显示两个 `report.txt`。修复候选显示 `report (1).txt` 和 `report.txt`。
- 在既有下载测试中增加对本次下载和已保存历史的断言。修复前 14 通过、2 失败，失败原因都是仍显示原名。修复后下载、下载气泡、浏览器面板、打包资源和启停相关测试 70 项通过。
