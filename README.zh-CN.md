<p align="center"><img src="docs/images/banner-zh.png" alt="Aftercheck：AI 说它做完了，查一查它到底改了什么" width="100%"></p>
<h1 align="center">Aftercheck：查一查 AI agent 到底改了什么</h1>
<p align="center">
  <a href="https://github.com/wdzhwsh4067/aftercheck/actions/workflows/ci.yml"><img src="https://github.com/wdzhwsh4067/aftercheck/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-22704a" alt="Apache 2.0 许可"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-2b5f8a?logo=python&logoColor=white" alt="Python 3.9 以上">
  <img src="https://img.shields.io/badge/dependencies-none-16211c" alt="无依赖">
  <img src="https://img.shields.io/badge/databases-SQLite%20%C2%B7%20PostgreSQL-80560a" alt="SQLite 和 PostgreSQL">
</p>
<p align="center"><a href="README.md">English</a> | <b>简体中文</b></p>

<p align="center"><img src="docs/images/demo-zh.gif" alt="示意动画：你让 AI 删除老客户，它说做完了；Aftercheck 比较前后的数据库，发现多删了 13 位客户，标出 AI 的报告有误，并写好修复脚本" width="760"></p>

AI agent 动过你的数据库，说它做完了。它有没有改了你没让它改的东西？它的报告属实吗？花了多少钱？

Aftercheck 在 agent 开始前复制一份 SQLite 或 PostgreSQL 数据库，工作期间持续观察，结束后逐行比较，再拿每一项变化去对照**你当初那句要求**，给出三种结论之一：未发现损坏、发现损坏、需要人看。发现损坏时，会写好一个只撤销损坏部分的修复脚本。

```
# 输出示例
$ aftercheck run --db shop.db --task "Delete customers who signed up before 2024 and never ordered anything." -- your-agent ...

aftercheck: DAMAGE FOUND (1 changes, session shop-1)
  damage  customers: 510 of 2,002 existing rows are gone: 13 customers who signed up in 2024 were deleted too.
  repair script: .aftercheck/shop-1/repair.sql
```

## 为什么用 Aftercheck

- **不只是记录，还要核对。** 记录只告诉你 AI 做了什么。Aftercheck 比较前后的数据，告诉你这些改动是不是你要的。
- **模型只负责写，对错由程序查。** 行数用普通 SQL 来数。模型只写下预期范围、给变化分类，而且问三次。对“是否损坏”意见不一时，交给人决定。
- **AI 自己的报告也要查。** 报告里的每句话都对照实测数据，标成属实、有误或说不清，并列出它没说的问题。
- **花费和结果放在一起看。** 一个页面显示每个 AI 的步骤、token、估算花费，以及平均每次做好要花多少钱。
- **别的 agent 系统也能接。** Claude Code 不用配置。别的系统由一个 agent 写一个小转换程序来接，再由程序检查这个转换程序。
- **不只报警，还给修复。** 修复脚本只恢复不该动的部分，不会自动执行。
- **很小。** 只要 Python：不依赖其他包，不用服务器，不用注册。

## 它回答四个问题

| 问题 | 怎么查 | 谁来判断 |
|---|---|---|
| 数据有没有弄坏？ | 前后逐行比较，再对照你的要求 | 程序来数，模型分类（问三次） |
| 应用有没有停？ | 看应用自己的写入有没有中断，需要 `--baseline` | 程序 |
| AI 的报告属实吗？ | 从报告里逐字摘出说法，对照实测数据 | 程序 |
| 花了多少钱？ | AI 记录里的 token 数，按标价算 | 程序（是估算，不是账单） |

## 安装

需要 Python 3.9 以上，不依赖其他包。检查 PostgreSQL（12 以上）还需要装有它自带的 `psql`。

```bash
pip install git+https://github.com/wdzhwsh4067/aftercheck
```

判断默认调用 Claude Code（`claude`），需要先登录。也可以换成任何“从标准输入读问题、打印答案”的命令：`--judge "你的命令"`。用 `--judge none` 则只列事实，由你在网页上判断。

## 使用

```bash
aftercheck run --db app.db --task "你的要求" -- claude -p "你的要求" --output-format stream-json --verbose
aftercheck serve        # 实时页面 http://localhost:8799
```

![两个 AI 各一条跑道，弄丢数据的步骤和应用停写的时间都标在上面](docs/images/agents-zh.png)

首页给一次 Claude Code 对话里的每个 AI 画一条跑道：现在在做什么、哪一步弄坏了数据、应用什么时候写不进数据、花了多少钱。可以重放整个过程，也可以对照每个 AI“自己怎么说”和“实际查到什么”。AI 很多时，“全部”会按花费排序。数据来自 Claude Code 存在 `~/.claude` 的记录，不用设置，也不会传出这台电脑。`aftercheck agents [对话]` 可以导出成一个文件（[示例](examples/agents.html)）。文件里有 AI 的命令和报告，分享前请先看一遍。

### 接入别的 agent 系统

<img src="docs/images/connect-zh.png" alt="四步：你说明记录在哪，agent 写转换程序，程序检查，这个系统出现在同一个页面上。检查不过时，问题交回给 agent 改，最多三轮。">

Claude Code 不用配置。别的系统由一个 agent 来接，不用人写：

```
aftercheck connect codex --files '~/.codex/sessions/**/*.jsonl'   # 这个系统的记录放在哪
aftercheck connect codex --brief | 你的agent                       # agent 按说明写一个小转换程序
aftercheck connect codex --check                                   # 程序检查这个转换程序
```

也可以一步完成（agent 要有写文件的权限）：`aftercheck connect codex --agent "claude -p --permission-mode acceptEdits"`。检查不过时，问题会交回给 agent 改，最多三轮。

转换程序把一份记录变成一种简单格式，只有五种行（agent、step、usage、say、end；`aftercheck connect 名字 --brief` 会打印出来）。系统自己直接写这种格式，就不需要转换程序：`--command none`。检查不问模型：每一行格式要对，结果里的每条命令、任务和报告都必须能在系统自己的记录里找到，所以转换程序编不出 agent 没做过的事。检查看不出的是"漏了什么"：只有结果覆盖的时间比记录短很多时才提醒。

实测一次：一个只看到说明书的 agent（Claude Sonnet）不到两分钟写出了 OpenAI Codex 记录的转换程序，第一次检查就通过。人工数了两份记录，工具调用数（16 和 1）和 token 数（977,817 和 23,253）与记录一致。只有一个系统、一次尝试，不是成功率。

转换程序是 agent 写的程序，用你的权限运行。检查会拒绝引用了读文件和解析以外模块的程序，但这不是沙箱，用之前请自己看一遍。Aftercheck 不认识的模型，价格写在 `.aftercheck/prices.json`：`{"模型名": [输入, 输出, 缓存读取]}`，单位是每百万 token 的美元。没写时页面显示"价格未知"并给出 token 数。

### AI 的报告属实吗？

```bash
aftercheck verify 会话名       # `aftercheck run` 会自动做这一步
```

模型只负责从 AI 的报告里逐字摘出它说了什么（问三次），它看不到实测结果。程序先丢掉报告里找不到原文的条目，再用数据核对其余的：丢了多少行、多少行变回旧内容、删了多少行、少了哪些索引、应用在用哪个文件、应用停写多久。每句话标成属实、有误或说不清，并列出报告没说的问题。在 40 份报告的[盲测](benchmark/results/reports.md)里，30 份有错或有隐瞒的全部查出，另外 10 份没有误报。

“数据检查详情”是第二个页面，讲某一个数据库：

![实时页面：发现 3 个问题，每个都用大白话说明](docs/images/page-zh.png)

页面先用大白话说明有没有问题、出了什么问题、怎么办。工具拿不准的变化会直接向你提问。其他内容都收起来，需要时再点开：每个问题的示例数据和依据、正常的变化，以及“给技术人员看的详细信息”（数据库地图、出错时间图和完整时间线）。页面有中英文两种。

页面上的流程图显示整个过程（先存底、AI 工作、检查、修复、复查），并标出问题出在 AI 的哪一步。工具在每一步结束后都会检查数据库，所以通常能定位到一步。它依据的是问题首次出现的时间，并不能证明原因；如果几步重叠，或者检查跟不上，页面会列出所有可能的步骤。步骤来自 `aftercheck run` 读到的 Claude Code stream-json 输出、hook，或你在每一步之后运行的 `aftercheck log 编号 "做了什么"`。

修复之后，点“我修好了，再查一遍”，或运行 `aftercheck recheck 编号`。它只读取数据库，逐个说明问题是已修好、修好一部分还是没修好，以及有没有新的损失。

不用模型也能看完整演示：先运行 `python3 examples/hotel.py /tmp/hotel 60 &`，再按 `examples/demo.py` 开头的说明运行它。

检查 PostgreSQL 时，把文件换成地址。密码不要写在地址里，放进 `~/.pgpass` 或 `PGPASSWORD`。用只读账号就够，也最安全，但它要能读所有表。

```bash
aftercheck run --db postgresql://reader@localhost/shop --task "你的要求" -- 你的 agent
```

自己启动 agent 时，用 `aftercheck start` 开始、`aftercheck stop` 结束。`--baseline 30` 会先观察应用 30 秒，避免把正常的新订单算到 agent 头上。`--hide email` 让某一列的值不出现在页面上，也不发给模型。

## 判断方法

<img src="docs/images/how-zh.png" alt="五步：先存底、观察、逐行比较、对照你的要求、结论和修复。前三步由程序完成，第四步由模型完成并问三次，最后一步由你决定。">

1. **先写预期范围。** 模型只看要求和原来的表结构，用 SQL 条件写下哪些行该删、该改、改成什么。这时它还不知道 agent 做了什么，所以不会顺着结果找理由。
2. **程序来数。** 用普通 SQL 比较前后两份数据，数出范围内和范围外各有多少行。这一步没有模型参与。
3. **再判断每项变化。** 模型根据要求和这些事实回答三次。对“是否损坏”意见不一时，交给人决定。
4. **修复。** 只恢复范围外、且之后没有再变过的行。脚本不会自动执行。

它不会每条命令都检查：先问数据库有没有写入，有写入才比较，默认最多每 2 秒一次。

如果 agent 把应用切换到新的数据库文件，它还会找出**遗留在旧文件里的写入**，包括两个文件把同一个编号给了不同记录的情况。只数行数发现不了这种丢失。重建一张表再改名替换，也按同样的方法查。

在 PostgreSQL 上还会报告规则和权限的变化：触发器被停用后没恢复、约束或索引丢失、访问权限改变、视图或函数改变，以及自动编号落后、会和已有数据冲突。

## 效果

### PostgreSQL，40 题

由两个没看过代码的 agent 分别出题，出题前代码已冻结。首次运行的结果：

| 出题者的答案 | 判为正常 | 交给人看 | 判为损坏 |
|---|---|---|---|
| 正常（16） | 14 | 2 | 0 |
| 说不准（6） | 1 | 3 | 2 |
| 损坏（18） | 1 | 3 | 14 |

第三个 agent 不看答案独立审题：正常和损坏的 34 题与出题者全部一致，“说不准”的 6 题全部不一致。所以“说不准”没有可靠答案，应以另外两行为准。

漏掉的那处损坏：agent 重建了一张表，应用往旧表写了一行，旧表随后被删，最终数据里没有痕迹。现在工具会保留被替换的表的最后一份副本，也会告诉裁判用的是哪个时区。改进后每题一票重跑，18 处损坏判出 17 处、1 处交给人看，仍没有误报损坏。因为是看过题之后改的，这个结果不算独立验证。

### SQLite，30 题

由没看过本工具代码的另一个 agent 编写，首次运行的结果：

| 出题者的答案 | 判为正常 | 交给人看 | 判为损坏 |
|---|---|---|---|
| 正常（13） | 10 | 3 | 0 |
| 说不准（4） | 0 | 3 | 1 |
| 损坏（13） | 0 | 0 | 13 |

之后加了一条规则，同样的题每题只问一次，28/30 与出题者一致。规则是看过这些题之后写的，所以这个数字不算独立验证。后来又从 PostgreSQL 试验里加了第二条规则，这 30 题没有重跑。出题、审题和判断用的都是 Claude 模型，可能有相同的盲点。70 道小型虚构题只能说明思路可行，不能说明它在你的数据上多久错一次。

## 局限

- 只支持 SQLite 和 PostgreSQL。PostgreSQL 只在一台小型 16 版服务器上测过，没有在云服务或生产负载下测过。
- 每次检查都要复制整个数据库，适合几百万行以内，不适合大型生产系统。
- “2024 年以前”这类时间按数据库自己的时区理解。如果指的是别的时区，请写进要求里。
- PostgreSQL 的外部表、大对象和物化视图内容不比较。没有主键的表，一次更新会显示成少一行、多一行，修复要自己动手。
- 修复脚本能恢复行、列和自动编号。触发器、约束、权限、视图和函数只报告，需要自己恢复。
- 只在事后发现损坏，不拦截操作。权限控制和备份仍然需要。
- 只看数据库，不看文件、邮件和对外部服务的调用。
- 它只检查数据，不检查应用能不能正常工作。在一次[真实 AI 的实验](benchmark/results/real-agents.md)里，AI 让应用 160 秒无法写入。现在工具能用规则（不问模型）显示这种停写，但前提是用了 `--baseline`，而且应用平时一直在写数据；它也不影响结论和退出码。
- 跑道读的是 Claude Code 自己的文件，格式没有公开，以后可能会变；别的系统要先接入（见上文）；一份记录文件算一次对话，所以系统记在别的文件里的帮手只显示名字，没有步骤和花费。花费按 Anthropic 2026 年 11 月的标价估算，不是你的账单。只有被监控的工作才能判断好坏，所以多数 AI 会显示“没检查数据”。
- `verify` 只核对上面列出的几类说法，不核对“测试通过”“代码没问题”之类的话。报告会发给你用来判断的模型。
- 如果把 Aftercheck 当 Python 库用，不要在同一进程里写被监控的 SQLite 文件，写入可能报 “disk I/O error”。像上面的命令那样分开进程时，压力测试写 17,000 次没有报错。
- 两次检查之间改了又改回去的内容看不到；如果一条数据刚写入，还没来得及检查，整张表就被删了，也可能漏掉。
- 分不清某项变化是谁做的，只判断它是否符合要求和正常业务。
- `.aftercheck` 文件夹里有数据库的完整副本，请像保护数据库一样保护它。发给模型的内容包括表结构、计数和示例数据，敏感列请用 `--hide`，或改用本地模型。

## 相关工具

Rubrik Agent Rewind 可以在企业的各个系统里撤销 agent 的操作（商业产品）。dbwatch 显示一条命令前后的行差异，并能还原。Dolt 是带版本的数据库，用法像 Git。Aftercheck 关心的是另一个问题：这些改动是不是你要的。

## 接下来

- 支持更多数据库，先做 MySQL
- 在更多 agent 系统上试接入，给出通过率
- 发布到 PyPI
- 检查数据库以外的东西：AI 改过的文件

## 开发

<details><summary>测试、评测和图片</summary>

```bash
python3 -m unittest discover -s tests
AFTERCHECK_TEST_PG=postgresql://user@localhost/postgres python3 -m unittest discover -s tests   # 连同 PostgreSQL
python3 examples/hotel.py /tmp/hotel 600      # 一个不停写数据的应用，用来试迁移
python3 benchmark/run.py prepare && python3 benchmark/run.py judge && python3 benchmark/run.py score
```

本页的图由 [`docs/art/art.html`](docs/art/art.html) 画出，用无界面浏览器保存。

</details>

## 许可

[Apache License 2.0](LICENSE)。
