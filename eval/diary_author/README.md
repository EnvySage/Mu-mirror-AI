# 日记作者验收

[用例](cases.json)包含十一组虚构文字，覆盖整理、日报、词典、引用、对话承接和撤权。它们用于核对读起来顺不顺和回答有没有依据。Graph 协议回归继续使用同仓的 agent_v2 评测用例。

## 复跑步骤

1. 使用隔离账号和合成记录。按每组的 given、steps 执行。指定日期是筛选条件，可用下方的隔离库资料命令。整理类直接从写作弹窗提交。
2. 两组使用相同的合成数据、授权和模型。多轮问题使用同一会话，复测时换新会话。记录渠道、模型、策略、测试日期和提交版本。等 UI 终态，抄录实际正文、摘要、回答、引用文字与跳转位置。记录缺失或失败的状态。
3. 先按 must 和 reject 检查硬条件，再从作者角度打分。事实、授权和引用错误不可用表达流畅抵消。没有结果填空，不计为通过。延迟单独记录，至少区分首个可用结果和完全结束。
4. 两个版本的结果可放在本机文件里填表。作者先看盲评表，最后再打开身份表。纯引用定位或权限用例可以直接核对硬条件。

运行位置为 AI 仓根目录。

```powershell
python -m eval.diary_author.blind_sheet --template diary-first.json
python -m eval.diary_author.blind_sheet --template diary-second.json
python -m eval.diary_author.blind_sheet --first diary-first.json --second diary-second.json --sheet diary-review.md --key diary-key.json
```

每条 JSON 值填实际结果，可以用换行承载多条记录。为了让评分不受版本名影响，正文里省略产品分支、模型和候选代号，单独记在本机实验笔记里。用可重复的 --case 参数可以只生成指定用例，适合先复跑一条。未脱敏的日记、实跑结果和身份表都留在本机。


## 装入固定日期资料

在隔离站注册短账号，例如 diary_author_demo。日期资料脚本只打印 SQL，不连接数据库。SQL 自身只允许在 mirror_diary_manual 或 mirror_diary_browser 执行，并检查账号已存在。每组使用自己的账号或从干净夹具开始，避免两组在同一天的资料混到同一份日报里。以下示例使用已有的手动联调容器。

```powershell
$env:PYTHONUTF8 = '1'
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python -m eval.diary_author.seed_sql --case report-mixed --username diary_author_demo |
  docker exec -i mirror-diary-manual-db-20261201 psql -X -U postgres -d mirror_diary_manual -v ON_ERROR_STOP=1
```

其他用例替换命令中的 report-mixed。word-revision 先加 --through 1，确认旧释义，再去掉这个参数添加第二条。不要把已生效的词义直接写入数据库。生成日报和撤权仍在产品页面执行。
