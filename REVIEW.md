# 文字核实手册

页面分两层: 数据层每天自动更新; 文字层(`config/objects_*.yaml` 的 qual/表格、`config/events_seed*.yaml`)需要核实。
本手册给核实者(人或模型)用。鲜度的判定规则在 `scripts/freshness.py`。

## 1. 什么时候核
- `python scripts/freshness.py --review` 输出待核清单。两种情形进清单: 核实日之后账本里又发生了属于该模块的事件; 或超过复核周期(L1/L2 14天, 其余45天)。
- `text: static` 的模块只有定义和 `{{指标}}` 自动填数, 不进清单。
- `late_data` 非空先修数据源, 再核文字。

## 2. 怎么核
1. 只处理清单里的模块。先读 `events` 列出的新事件, 再逐句核对现有文字。
2. 事实回原件: 法案与行政令读 govinfo/congress.gov 原文, 判决读法院文书, 发行读财政部新闻稿, 日本读财务省/内阁府/日银原页。读不到原件的, 写明「据某家报道」。
3. 没查到的写「截至某日未查到」, 不写推测; 推断写「推断」并给依据。
4. 数字能由数据填的改用 `{{指标}}`(清单见 `build_site.us_metrics`), 不手写。
5. 改完把 `verified` 写成当天。没有逐句核过的模块不许改日期。
6. 发生过的事件在 `events_seed*.yaml` 的 label 里写明结果; 新的节点补进去, 估计的日期标 `dtype: 估计`。
7. 不增删模块, 不改用户定的结构、判断和预测。判断与新事实冲突时在文字里并列写出, 由用户定。

## 3. 上线
`git pull --rebase` → 构建预览 → 提交(只提交 config 与代码) → push → `gh workflow run update-dashboard -f mode=daily` → 跑完后打开线上页面核对改动处。
