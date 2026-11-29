# DeepSeek → OpenWebUI 聊天记录转换

把 DeepSeek 网页版导出的聊天记录（`deepseek_data-YYYY-MM-DD.zip`）转换成
[OpenWebUI](https://openwebui.com) 可以直接导入的 JSON 文件。

纯 Python 标准库实现，无第三方依赖，Python 3.9+。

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
文件已保存到 ~/output.json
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

退出码：`0` 成功（含「没有匹配项」），`1` 输入文件无法解析，`2` 参数错误。

## 转换规则

DeepSeek 的一条消息由若干 `fragments` 组成，转换后合并成 OpenWebUI 消息里的 Markdown：

| DeepSeek 片段 | 转换结果 |
| --- | --- |
| `REQUEST`（用户消息） | 原文 |
| `RESPONSE` | 原文，多个片段按顺序拼接 |
| `THINK` | 折叠块 `<details type="reasoning" done="true">`，连续的思考合并为一个 |
| `TOOL_SEARCH` | 折叠块：搜索词 + 结果标题/链接；结果同时写入消息 `sources`（引用面板可用） |
| `TOOL_OPEN` | 折叠块：网页标题、链接和摘要；同样写入 `sources` |
| 其他类型 | 折叠块显示类型与原始字段（JSON），并在终端提示「未识别的片段类型」 |

结构映射：

| DeepSeek | OpenWebUI |
| --- | --- |
| 会话 `id` | 按 `uuid5(namespace, 会话id:消息id)` 生成稳定 UUID，重复转换结果一致 |
| `messages[].parent_id` | `parentId`，并据此补全 `childrenIds` |
| `current_message_id` | `history.currentId`（找不到时取最后一条消息） |
| `inserted_at` / `updated_at` | 秒级 Unix 时间戳；消息时间保证单调不减，避免同一秒内乱序 |
| `status == "FINISHED"` | `done` |
| `pinned` | `pinned` |

输出是一个 JSON **数组**，每个元素是 `{"chat": {...}, "meta": {...}, "pinned": ..., "created_at": ..., "updated_at": ...}`，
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

测试覆盖：样例包解析、时间格式、包装目录/解压目录兼容、消息树一致性、
思考/搜索内容的渲染、日期筛选，以及交互式与非交互式的 CLI 流程。

## 目录结构

```
tools.py              命令行入口
ds2owui/deepseek.py   解析 DeepSeek 导出包
ds2owui/openwebui.py  生成 OpenWebUI 导入 JSON
ds2owui/cli.py        交互式命令行
samples/              测试用的导出包
tests/                单元测试
```

## 关于隐私

`samples/` 里的样例仅用于回归测试。真实的、含个人隐私的导出文件请放在本机其他位置，
或使用 `samples/private_*`、`samples/secret_*` 命名（已被 `.gitignore` 忽略），
不要提交到仓库。
