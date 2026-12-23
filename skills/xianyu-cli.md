---
name: xianyu-cli
description: 闲鱼日常操作统一用 xianyu 命令：看状态、商品、订单、会话、发货规则，上架、改价、回复、发货、扫码登录。凡是闲鱼操作先用它，不手拼接口、不直接读数据库。
---

# 闲鱼操作：只用 `xianyu` 命令

在这台机器上直接用，不用登录后台。命令都输出 JSON。完整清单：`xianyu -h`。

| 想做什么 | 命令 |
|---|---|
| 看服务和账号是否正常 | `xianyu status` |
| 看正在售的商品 | `xianyu items` |
| 看待发货订单 | `xianyu orders --pending` |
| 看会话 / 聊天记录 | `xianyu chats` / `xianyu messages <会话ID>` |
| 看发货内容 / 规则 / 记录 | `xianyu cards` / `xianyu rules` / `xianyu logs` |
| 上架 | `xianyu publish --title 标题 --desc-file 描述.txt --price 0.01 --image 图.png` |
| 改价 | `xianyu price <商品ID> <新价格>` |
| 回复买家 | `xianyu send <会话ID> <买家ID> "内容"` |
| 给订单发货 | `xianyu deliver <订单ID>` |
| 加发货内容和规则 | `xianyu card-add <名称> <内容文件>`，再 `xianyu rule-add <关键词> <内容ID>` |
| 开 / 关规则 | `xianyu rule-on <规则ID>` / `xianyu rule-off <规则ID>` |
| 掉线后重新登录 | `xianyu login`，把返回的二维码图片发给用户扫 |

## 必须遵守

1. 会改东西的命令，不带 `--yes` 只给计划（退出码 4）。把计划给用户看，**用户同意后**才加 `--yes`。
2. 多个账号时必须写 `--account <账号ID>`。
3. 两次上架至少隔 5 分钟，命令会拦住；不要绕开。
4. 同一个命令连续失败 2 次就停，把 `error` 原文告诉用户，不换办法硬试。
5. 扫码、滑块、身份验证都由用户本人处理。
6. 登录靠一个一直开着的 Chrome 窗口，**不要关它**，也不要关闭或清理 `browser_data/login_*`。
7. 不输出 Cookie、token、密码；不把买家信息发到别处。
8. 命令里没有的功能（改标题描述、下架、删除），先告诉用户，不要自己拼接口。

退出码：0 成功；1 失败；2 服务连不上；3 后台拒绝访问；4 只是计划，没执行。
