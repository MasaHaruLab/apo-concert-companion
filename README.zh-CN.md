# APO 音乐会伴学

[English](README.md) · 中文

![网站上的一场音乐会](assets/site.zh-CN.png)

给奥克兰爱乐乐团(Auckland Philharmonia,APO)的音乐会做的听前准备。每场一页:节目单、每首作品选了哪一版录音和为什么、研究资料、照着那版录音写的聆听指南。中英文都有,在网页顶上切换。

- **直接看**:<https://concert-master-theta.vercel.app/?lang=zh>
- **换成你的乐团**:填四样,不改代码,见[换成你的乐团](#换成你的乐团)
- **公众号**:鱼头烤玉米(文章列在下面)

## 里面有什么

- 31 场音乐会:2026 年 9 场,2027 年 22 场。30 场有研究资料和聆听指南;剩下一场是 2027 年 8 月的久石让,乐团还没公布曲目。
- 这 30 场都有 Spotify 歌单。22 份是程序建的;另外 8 份是我自己动手排的,录音和指南里写的不一定是同一版。
- 做出这些内容的程序:读乐团官网的节目单,让模型查乐评、挑录音、写资料,再到 Spotify 建歌单并逐轨核对。

两件事先说清楚。研究资料、指南和选版理由是 AI 写的,附了出处,仍然可能有错。选录音靠的是乐评人的文字,AI 没有听过这些录音。

和 ChatGPT 的讨论原文、我自己写的听感不在这里。程序里存讨论的部分留着,你可以用在自己的讨论上。

## 在自己电脑上看

不需要任何账号或密钥。要有 Python 3.11 或更新的版本(`python3 --version` 看一下)。把仓库克隆下来,或者点 Code → Download ZIP 解压,在那个文件夹里运行:

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/cm serve
```

浏览器打开 <http://127.0.0.1:8787>。按 Ctrl-C 停。

只在 Mac 上跑过。Windows 上把 `.venv/bin/` 换成 `.venv\Scripts\`,没有试过。

想要一份能放到任何静态空间的网页:`.venv/bin/cm site`,结果在 `local/site/`。

## 换成你的乐团

改的是参数,不用改程序。2026 年 12 月 24 日拿四家美国乐团试过:休斯敦、俄勒冈、纽约、底特律。

先照上面装好,要用 `git clone` 下来的那份。然后:

```bash
.venv/bin/cm new-orchestra \
  --name "Houston Symphony" --timezone America/Chicago \
  --listing "https://houstonsymphony.org/performance-calendar/" \
  --concert "https://houstonsymphony.org/performance/tchaikovskys-symphony-no-6/"
.venv/bin/cm check-site
```

要给的是四样,都从乐团官网上抄:

1. 乐团名字
2. [时区](https://data.iana.org/time-zones/tzdb/zone1970.tab)
3. 列出音乐会的那一页
4. 随便一场音乐会的网址

`new-orchestra` 把它们写进 `orchestra.toml`,把我的音乐会挪到 `local/previous-orchestra/`,网页换成你那家的名字。`check-site` 打开列表页和三场音乐会,用大白话说读不读得了,不用模型,也不用密钥。这两条命令,四家各用了 5 到 8 秒。

没有 ❌ 了,再接上模型(下一节第 1、2 步),先读三场:

```bash
.venv/bin/cm monitor --limit 3
.venv/bin/cm serve
```

拿这三场和官网对一遍。对得上,再运行 `.venv/bin/cm monitor` 读完整季:一场约 35 秒,30 场不到 20 分钟。研究资料、录音和歌单在那之后做,命令在下一节。这一步慢得多:休斯敦一场的研究资料花了 10 分钟,用的是你自己的模型额度。

`orchestra.toml` 里其余的都可以不填,每一项旁边有说明:只跟哪几个系列、场地、中文名、乐季从几月开始。

### 官网读不了怎么办

- **官网不让程序进**(`check-site` 报 403、406 或“waiting room”),**或者日期要等浏览器打开才填上**(纽约和底特律是这样)。用浏览器打开那一场,把网页存成文件,再读这个文件:`.venv/bin/cm monitor --url "https://……那一场的网址……" --page saved.html`。一次一场。
- **列表页在程序眼里是空的。** 换乐季页或系列页试试,不用日历页。或者把音乐会的网址一条条写进 `orchestra.toml` 的 `explicit_urls`。

有三家的日历页读不到,换一页就行。2026 年 12 月 24 日用 `check-site` 试的结果:

- **波士顿**:填乐季页 `https://www.bso.org/seasons/2026-27-bso-season`,列出 44 场。
- **芝加哥**:填 `https://chicagosymphony.org/concerts-tickets/on-stage/chicago-symphony-orchestra/`,旧的 `cso.org` 会被拦下。这一页只列最近的几场,那天是 8 场。
- **洛杉矶**:填乐季页 `https://www.laphil.com/campaigns/walt-disney-concert-hall-202627`,单场网址从这一页的链接里抄(开头得是 `https://laphil.mybasker.com/events/instances/`,别的是音乐节介绍页)。列出 12 场,不是整季,缺的写进 `explicit_urls`。

三家抽的三场都读得到,再往后我没有做。

旧金山把程序送进排队页,明尼苏达回 403,亚特兰大回 406,匹兹堡的单场页回 403。这四家要用存网页的办法,我没有替哪一家走完过。

### 换了也不会变的

- 网页只有英文和中文。要别的语言得改网页。
- 同一套节目演几天,算一场,排在第一天。想跟别的日子,写在 `[performance_preferences]` 里。
- 把材料交给写稿程序的那一段,是照我自己的中文文章写的。

## 接自己的 Spotify 和模型

想让它替你挑录音、建歌单,才需要这一步。

1. `cp config.example.toml config.toml`,改 `config.toml`。这个文件不会进 git。
2. **模型**:`[llm]` 里的 `backend` 三选一。`claude_cli` 用本机登录好的 Claude Code,`codex` 用本机登录好的 Codex,`anthropic_api` 用 API 密钥(按量收费)。
3. **Spotify**:账号要是 Premium 会员,Spotify 的 Web API [要求这个](https://developer.spotify.com/documentation/web-api/concepts/apps)。在 [Spotify 开发者后台](https://developer.spotify.com/dashboard) 建一个应用,Redirect URI 填 `http://127.0.0.1:8888/callback`。
4. 密钥写进 `~/.config/concert-master/secrets.env`,不要写进仓库:

   ```
   SPOTIFY_CLIENT_ID=你的
   SPOTIFY_CLIENT_SECRET=你的
   # 只有 backend = "anthropic_api" 时才要
   # ANTHROPIC_API_KEY=你的
   ```

5. `.venv/bin/cm spotify auth` 在浏览器里授权一次,再用 `.venv/bin/cm doctor` 看还缺什么。GitHub 那几行是可选功能,打叉不影响下面两件。

然后(要用 `git clone` 下来的那份,它每做完一步会在本机记一笔提交,不推出去):

- 重写一场的研究资料:`.venv/bin/cm run --concert 2027-02-12-eroica --stages research --force --no-push`
- 用自己的账号建一场的歌单:先删掉那一场文件夹里的 `playlist.json`(里面记的是我的歌单),再运行 `.venv/bin/cm run --concert 2027-02-12-eroica --stages spotify --force --no-push`

其他部分都是可选的,各看各的说明:在 ChatGPT 里聊音乐会并存回自己的私有仓库,见 [chatgpt/SETUP.zh-CN.md](chatgpt/SETUP.zh-CN.md);Mac 上的定时任务,见 `ops/install-macos.sh`;GitHub Actions 的例子,在 [examples/github-workflows](examples/github-workflows)(放在这里是为了不让它们自动运行)。

## 文件在哪

```
orchestra.toml 跟哪家乐团:换乐团只改这一个文件
concerts/      每场一个文件夹,从 concerts/INDEX.zh-CN.md 进去
content/en/    英文版
src/           程序和网页
tests/         自带测试
```

跑测试:`.venv/bin/pip install -e '.[dev]'`,然后 `.venv/bin/python -m pytest` 和 `node --test tests/*.test.mjs`。

## 公众号“鱼头烤玉米”里的音乐文章

- [在另一双手上，重逢贝多芬第四钢琴协奏曲](https://mp.weixin.qq.com/s/8aqqQRsiLgZjsG-r1PVM1Q)(2026 年 10 月 15 日那一场)
- [APO 2026 年开年三场交响乐观后感](https://mp.weixin.qq.com/s/BedX7sYNgmvDT7WpbQQKEQ)
- [「从此除却巫山不是云」——我的巴赫《无伴奏大提琴组曲》版本私人演化历程](https://mp.weixin.qq.com/s/5DsDKrgjZhyRVI2ZZ0shZA)
- [《魔王》：在恐惧与解释之间，人类最脆弱的那条线](https://mp.weixin.qq.com/s/UoQzgWwpF0c-0H9g_MsWRg)

## 许可

程序是 [MIT](LICENSE)。文字内容是 [CC BY-NC 4.0](CONTENT-LICENSE.md):可以转载、改编,要署名,不能拿去卖。

这是个人项目,和 Auckland Philharmonia、Spotify 都没有关系。时间、场地和票务以[乐团官网](https://aucklandphil.nz)为准。
