# DeepSeek → OpenWebUI 聊天记录转换

把 DeepSeek 网页版导出的聊天记录（`deepseek_data-YYYY-MM-DD.zip`）转换成
[OpenWebUI](https://openwebui.com) 可以直接导入的 JSON 文件。

纯 Python 标准库实现，无第三方依赖，Python 3.9+。

> 本项目由 **DeepSeek Harness** 开发，基于 [Apache License 2.0](LICENSE) 开源。


## 快速开始

```bash
# 交互式：启动后选择「导出全部」或「指定时间段」
./tools.py -i samples/deepseek_data-2026-11-29.zip output.json

# 直接导出全部，不再交互
./tools.py samples/deepseek_data-2026-11-29.zip output.json --all

# 只导出某段时间（按本机时区计算日期）
./tools.py samples/deepseek_data-2026-11-29.zip output.json --from 20261101 --to 20261130 -y
```

然后在 OpenWebUI 里依次进入 **左下角头像 → Settings → Data Controls → Import Chats**，
选择生成的 `output.json`。

## 交互流程

```
DeepSeek → OpenWebUI 聊天记录转换
Version : 1.0 (Build 20261129)
By Xiaoxiaoyu1321
开发：DeepSeek Harness · 许可：Apache License 2.0
输入文件：~/deepseek_data-2026-11-29.zip
目标文件：~/output.json
正在解析文件..........
找到 2 个对话。

选择一个导出方案(1)：
1.导出全部
2.指定的时间段

> 2

分析中......
最早的记录日期：20261129
最晚的记录日期：20261129
请输入要导出的起始日期(20261129)：
请输入要导出的结束日期(20261129)：

分析中.....
找到 2 个匹配项：
1.[20261129] 问候回应
2.[20261129] 广州今日天气晴朗

是否确认导出(Y/n)：
正在导出.......
[1/2] [20261129] 问候回应
[2/2] [20261129] 广州今日天气晴朗

导出完成。
文件已保存到 ~/output.json（2 个对话，6 条消息）
```

日期支持 `20261129`、`2026-11-29`、`2026/11/29`、`2026.11.29` 几种写法；
起止日期写反了会自动交换。当标准输入不是终端（例如脚本里）时会自动按「导出全部」处理，
不会卡住等待输入。

## 命令行参数

| 参数 | 说明 |
| --- | --- |
| `-i, --input` | DeepSeek 导出的 zip 或已解压目录；也可作为第一个位置参数 |
| `-o, --output` | 输出 JSON；也可作为第二个位置参数；默认 `<输入名>_openwebui.json` |
| `-a, --all` | 导出全部对话，跳过选择菜单 |
| `--from`, `--to` | 起止日期，指定后直接进入时间段筛选 |
| `-y, --yes` | 跳过「是否确认导出」的确认 |
| `--model` | 写进对话的模型名，默认 `deepseek-chat` |
| `-V, --version` | 版本信息 |

退出码：`0` 成功（含「没有匹配项」），`1` 输入文件无法解析或生成结果自检失败，`2` 参数错误。

## 转换规则

DeepSeek 的一条消息由若干 `fragments` 组成，转换后合并成 OpenWebUI 消息里的 Markdown：

| DeepSeek 片段 | 转换结果 |
| --- | --- |
| `REQUEST`（用户消息） | 原文 |
| `RESPONSE` / `TEMPLATE_RESPONSE` | 原文，多个片段按顺序拼接 |
| `THINK` | 折叠块 `<details type="reasoning" done="true">`，连续的思考合并为一个 |
| `FILE` | 「附件」列表：文件名、图片尺寸、文件大小 |
| `TOOL_SEARCH` | 折叠块：搜索词 + 结果标题/链接；结果同时写入消息 `sources`（引用面板可用） |
| `TOOL_IMAGE_SEARCH` | 折叠块：图片搜索结果；同样写入 `sources` |
| `TOOL_OPEN` | 折叠块：网页标题、链接和摘要；同样写入 `sources` |
| `READ_LINK` | 折叠块：读取到的链接列表；同样写入 `sources` |
| `CONTENT_RISK` | 引用块提示（如「AI 生成内容仅供参考」） |
| `PARTIAL_FILE_READ` | 引用块提示：附件只读取了若干百分比，回复可能不完整 |
| 其他类型 | 折叠块显示类型与原始字段（JSON），并在终端提示「未识别的片段类型」 |

DeepSeek 的消息状态不是 `FINISHED`（`INCOMPLETE` / `TIMEOUT` / `CONTENT_FILTER` /
`CONTEXT_LENGTH_EXCEEDED`）时，正文末尾会补一行说明。导入的是已经结束的历史记录，
所以 `done` 一律写成 `true`，避免 OpenWebUI 把它们当成仍在生成的消息。

结构映射：

| DeepSeek | OpenWebUI |
| --- | --- |
| 会话 `id` | 按 `uuid5(namespace, 会话id:消息id)` 生成稳定 UUID，重复转换结果一致 |
| `messages[].parent_id` | `parentId`，并据此补全 `childrenIds` |
| `current_message_id` | `history.currentId`（找不到时取最后一条消息） |
| `inserted_at` / `updated_at` | 秒级 Unix 时间戳；消息时间保证单调不减，避免同一秒内乱序 |
| `status == "FINISHED"` | 正文是否附带「未正常结束」说明 |
| `pinned` | `pinned` |
| 会话标题 | 压平换行/多余空白，超过 120 字截断，空标题用「未命名对话」 |

### 修复断开的父消息

DeepSeek 导出里，同一会话中较早轮次的 `parent_id` 偶尔会变成 `null`，导致一个会话出现
多棵树；OpenWebUI 只显示 `currentId` 所在的那条链，其余消息就看不见了。

转换时会把这类「断根」按消息原始顺序接回上一条消息，并对生成的树做检查（只有一个根、
父子关系互相一致、`currentId` 是叶子、所有消息都能从根到达）。修复了多处时终端会提示：

```
⚠ 修复了 895 处断开的父消息链接（DeepSeek 导出中部分轮次的 parent_id 为空）。
```

写文件之前还会跑一遍 [ds2owui/validate.py](ds2owui/validate.py) 的自检，不通过就报错退出，
不会生成一个「能导入但缺消息」的文件。

## 大规模导出

用一份 600 MB、3367 个对话、42718 条消息（含 700 张图片附件）的真实导出实测：

- 转换耗时约 45–50 秒，峰值内存约 530 MB；
- 生成约 170 MB 的导入 JSON，自检通过、可被 `json.load` 正常读取；
- 时间筛选（`--from/--to`）在同样的包上约 20 秒完成；
- 匹配列表最多显示 30 条，其余仍会全部导出，避免刷屏。

图片/文件附件不会被塞进 JSON（会体积爆炸），只在消息里保留文件名与尺寸；
原文件仍在导出包的 `chat_sessions/*_files/` 里。

## 烧机测试

[scripts/burn_in.py](scripts/burn_in.py) 对转换器做四阶段压测：

1. **连续多轮全量转换**：耗时、子进程峰值内存、输出 SHA-256（顺带验证结果可复现）；
2. **多进程并发转换**：并发结果必须与串行结果逐字节一致；
3. **18 项健壮性用例**：坏 zip、空包、外层目录、`__MACOSX`、重复消息 id、自引用父节点、
   片段字段类型错误、未知片段、2 万条消息的会话、3 MB 单条正文、异常标题、非法 UTF-8、
   空会话、解压目录、1000 个会话等；
4. **模糊测试**：随机破坏会话 JSON，只允许正常转换（且通过自检）或明确的 `ExportError`。

```bash
# 完整烧机（大包建议 rounds=2 workers=2）
python3 scripts/burn_in.py --input samples/xxx.zip --rounds 2 --workers 2 --fuzz 200

# 只跑健壮性与模糊测试，几秒钟出结果
python3 scripts/burn_in.py --skip-heavy --fuzz 500 --seed 42
```

600 MB 真实导出包上的实测结果：

| 项目 | 结果 |
| --- | --- |
| 两轮全量转换 | 25.7 s / 23.1 s，均 169.7 MB，SHA-256 完全一致 |
| 2 进程并发 | 30.7 s，退出码 0，输出与串行一致 |
| 峰值内存 | 约 506 MB |
| 18 项健壮性用例 | 全部通过 |
| 200 例模糊测试 | 全部通过 |
| 结论 | PASS（总耗时 92 s） |

烧机过程中发现并修掉的问题：`currentId` 可能指向非叶子节点（重复 id 等脏数据）、
`system` 角色需要映射为 `user`、`fragments` / `results` 被破坏成非列表时崩溃。
这些现在都有对应的单元测试或烧机用例。

## 输出结构

输出是一个 JSON **数组**，每个元素形如：

```json
[
  {
    "chat": {
      "title": "广州今日天气晴朗",
      "models": ["deepseek-chat"],
      "history": {
        "currentId": "…",
        "messages": {
          "…": {"id": "…", "parentId": null, "childrenIds": ["…"], "role": "user",
                 "content": "今天的天气", "timestamp": 1795925991, "done": true}
        }
      },
      "options": {}
    },
    "meta": {"tags": []},
    "pinned": false,
    "archived": false,
    "created_at": 1795925991,
    "updated_at": 1795925991
  }
]
```

即 OpenWebUI 文档里的标准导入格式（也兼容不带 `chat` 外壳的旧格式）。

## 调研依据

OpenWebUI 的导入格式来自官方文档
[Import & Export](https://docs.openwebui.com/features/chat-conversations/data-controls/import-export)
（`Chat Import JSON Schema` 一节），并用后端源码核对过字段处理逻辑：
`ChatImportForm`、`Chats.import_chats()`、`_history_messages()` 以及
`utils/middleware.py` 中 `sources` 的构造方式。要点：

- 导入文件必须是数组，元素带 `chat` 键（没有时按旧格式自动包一层）；
- `history.messages` 是消息树，必须给出 `parentId` / `childrenIds` / `currentId`；
- 消息支持 `role`、`content`、`timestamp`、`model`、`done`、`sources` 等字段，
  导入时会为每条消息补上 `user_id`；
- 导入不会覆盖已有对话，每次导入都会分配新的会话 id。

## 开发与测试

```bash
python3 -m unittest discover -s tests -t . -v
```

测试覆盖：样例包解析、时间/标题清洗、包装目录/解压目录兼容、消息树一致性、
各类片段（附件、思考、搜索、图片搜索、链接、风险提示、中断状态）的渲染、
断根修复、导入数据自检，以及交互式与非交互式的 CLI 流程。

## 目录结构

```
tools.py              命令行入口
ds2owui/deepseek.py   解析 DeepSeek 导出包
ds2owui/openwebui.py  生成 OpenWebUI 导入 JSON
ds2owui/validate.py   导入数据结构自检
ds2owui/cli.py        交互式命令行
samples/              测试用的导出包
tests/                单元测试
```

## 开源许可

本项目基于 [Apache License 2.0](LICENSE) 发布。

- 开发：本项目由 **DeepSeek Harness** 完成开发（需求调研、格式分析、编码、
  测试与烧机压测），提交历史可追溯；
- 版权：Copyright 2026 Xiaoxiaoyu1321，详见 [NOTICE](NOTICE)；
- 你可以自由使用、修改、分发，但需保留版权与许可声明；分发修改版本时请附上
  `LICENSE` 与 `NOTICE`。

## 关于隐私

`samples/` 里的样例仅用于回归测试。真实的、含个人隐私的导出文件请放在本机其他位置，
或使用 `samples/private*`、`samples/secret*` 命名（已被 `.gitignore` 忽略），
不要提交到仓库。
