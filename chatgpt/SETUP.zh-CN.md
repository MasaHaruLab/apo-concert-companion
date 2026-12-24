# ChatGPT 接入：聊音乐会，并把讨论存进自己的仓库

[English](SETUP.md) · 中文

这一步可选，不接也能看网站。

做法：让 ChatGPT 项目通过它自带的 GitHub 连接读你自己的那份仓库，聊完在对应场次的 `discussion/` 目录新建对话原文。本地同步和写作打包会读取这些文件，不需要另做私人 GPT，也不需要 token。

讨论原文会写进仓库。**用来聊天的那份仓库请设成私有**，不要直接写进公开的 fork。

## 一次设置

1. 在 ChatGPT 建一个项目，比如叫“APO 音乐会”。
2. 打开 [project-instructions.zh-CN.md](project-instructions.zh-CN.md)，把 `your-name/concert-master` 换成你自己的仓库，从“我是‘APO 音乐会伴学’”开始全文贴进项目的 Instructions。
3. 确认这个项目可以用 GitHub 连接，并且能访问你的仓库。

之后在项目里自然说话就行，例如“昨晚那场我一直在想第二乐章”。

## 归档约定

- **位置**：`concerts/<年份>/<场次目录>/discussion/`；场次目录以 `concerts/INDEX.md` 和场次 `README.md` 为准。
- **写法**：每次只新建 `YYYY-MM-DD-主题.md`，重名加 `-2`、`-3`；不修改、不覆盖、不删除已有文件。
- **内容**：上一次归档之后双方的逐字原文，同一段不重复写。
- **失败**：工具只读、没权限或写入失败时如实说明，不假装已经保存。

## 同步和检查

- `cm sync` 从 GitHub 拉取新的讨论文件并重建导航。
- `cm discussion status 2026-10-15` 看某一场收到了哪些讨论。
- `cm verify-channel 2026-10-15` 检查是否至少有一次双方消息同步到本地。它证明不了以后每一轮都会自动保存，连着聊几轮再去 `discussion/` 里数一遍才算数。
- ChatGPT 写不进 GitHub 时，可以从 ChatGPT 导出数据，再运行 `cm discussion import <导出的 zip> --concert 2026-10-15`。
