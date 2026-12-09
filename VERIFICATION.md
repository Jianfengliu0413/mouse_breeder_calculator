# Mouse Breeding Planner — 验证报告

日期：2026-12-08 · 环境：Python 3.12 · Streamlit 1.68.0 · pandas 3.0.6
被测文件：`app.py`（多项目版，原 `app_v2.py`；v1 已移除）、`test_app.py`

---

## 一句话结论

`app.py` **能运行，但不是“多项目 breeding 管理工具”**：它是单项目需求计算器，无法同时表达 Project A（自繁转基因）和 Project B（外购 WT）。
`app.py` 已把 project 作为一等对象，A/B 可分别配置、分别计算，并在 Summary 里共享手术量与 licence。**14 个 smoke test 通过。**

---

## 1. 怎么验证的

| 方法 | 命令 / 结果 |
|---|---|
| 语法检查 | `python -m py_compile app.py` → OK |
| 无头运行 | `streamlit run app.py --server.headless true` → `/_stcore/health` **200** |
| UI 逻辑 | `streamlit.testing.v1.AppTest.from_file(...).run()` → 无 exception |
| 边界情况 | 年龄区间反转、空需求表、新增 project、source 切换、0 动物 |
| 回归测试 | `python -m pytest test_app.py -q` → **14 passed** |
| 数值复核 | 与独立手算对比（见第 3 节） |

`test.ipynb` **不是测试**：里面只有一次在 Jupyter 里执行 `streamlit run ...` 的语法错误记录。

---

## 2. v1（`app.py`）能做什么

- 需求表可编辑（cohort / surgery month / target animals），`data_editor` 动态增行。
- 指标链完整：target → theoretical pups → planned pups → litters。
- 每个 cohort 的出生窗口与配种窗口计算正确：
  September 2027 → **23 Jun – 05 Aug 2027**（与独立手算一致）。
- 年龄区间校验（max < min 时 `st.error` + `st.stop`）。
- 容量 scenario（dams × litters/dam × litter size × 概率）。

---

## 3. v1 的问题（按严重性）

### 3.1 同一页给出两个不同的 litters 数

- 顶部指标 `Required litters = 14`（用总量 60 pups 一次向上取整）。
- 下面 cohort 表相加 = **16**（7 + 3 + 3 + 3）。
- 窝不能跨 cohort 共用，**16 才是真实需求**；14 少算 2 窝（约 9 只 pup、3.6 只可用）。

### 3.2 没有 project 维度

一组全局参数（genotype 50%、retention 80%、age 8–10 周）套在所有行上。
把 Project B 的 36 只 WT 加进表里，会得到：

```
36 / (0.5 × 0.8) = 90 pups → 20 litters
```

而 B 是外购 WT，**需要 0 窝**。age window 也会用错（B 是 8–12 周）。

### 3.3 “容量足够”与时间无关

`4 dams × 3 litters = 12 litters → 21.6 usable ≥ 24?` 判定为不足/足够，但
9 月出生窗口只有 6 周，一只 dam 在该窗口**只产 1 窝**：4 dams → 4 litters → **7.2 usable**。
工具把“一生 3 窝”当成了“窗口内 3 窝”。

### 3.4 其他

| 问题 | 影响 |
|---|---|
| 没有 sex balance 检查 | 只显示 expected M/F，不校验“每性别至少 6 只” |
| 没有 licence | 60 / 80 的限额完全不参与计算 |
| `Expected target` 恒等于 target | 因为 pups 向上取整到刚好够，看起来永远“零缓冲” |
| `use_container_width` 已弃用 | Streamlit 公告 2025-12-31 后移除；当前 1.68 仍可用但会告警 |
| `requirements.txt` 写 `pandas<3.0` | 实际环境是 3.0.6，虽然能跑，但声明与实际不一致 |

### 3.5 已修复：新增 project 时报 DateColumn 类型错误

**现象**

```
StreamlitAPIException: The configured column type `date` for column
`Surgery month` is not compatible for editing the underlying data type `string`.
```

**原因**：pandas 3 把字符串列推断为 `str` dtype；新建 project 的空表用
`object`，编辑后返回的表也可能变成 `str`。`st.column_config.DateColumn`
只接受 datetime 列。

**修复**（`app.py`）

- `EMPTY_DEMAND` 的 `Surgery month` 改为 `datetime64[ns]`；
- 新增 `demand_for_editor()`：每次渲染前和编辑后都把该列 `pd.to_datetime`、
  把数量列 `pd.to_numeric`，兼容旧 session（字符串日期会自动转换，无需重置）。

**回归测试**：`test_empty_project_has_datetime_column`、
`test_legacy_string_demand_is_coerced`（现共 8 个测试）。

---

## 4. 多 project 应该怎么管（v2 的做法）

### 4.1 数据模型

```
projects[pid] = {name, source, genotype, retention, litter, gestation,
                 lpdw, age_min, age_max, licence, lead_weeks,
                 arrival_loss, buffer}
demand[pid]   = DataFrame[Cohort, Surgery month, Animals needed]
```

- **source** 决定计算路径：
  - `In-house cross`：animals → planning target → pups → litters → **dams**
  - `Vendor`：只算 **order-by date** 和到货数量，不产生窝和 dam
- **每个 project 独立**的 genotype / retention / age window / licence / buffer。
- **共享**的只有手术能力（4 台/周），在 Summary 里汇总。

### 4.2 每个 cohort 的计算

```
planning target = animals × (1 + safety buffer)
pups            = ceil(planning target / (genotype × retention))
litters         = ceil(pups / litter size)
dams            = ceil(litters / litters per dam in window)   # 默认 1
expected usable = litters × litter size × genotype × retention
DOB window      = [first surgery − max age, last surgery − min age]
setup window    = [DOB start − gestation, DOB end − gestation − mating lag]
set up by       = setup window end  (每窝最晚配种日)
```

关键变化：**dams 是按窗口算的**，不是按“一生 3 窝”。

### 4.2.1 需求表导入（paste / upload）

Streamlit 的 `data_editor` 一次只能粘贴一个单元格，所以加了独立入口：
粘贴 Excel 区块（tab 分隔）或上传 CSV/TSV/Excel。解析逻辑在 `demand_import.py`：

- 读取：`sep=None` 自动判断分隔符，支持表头/无表头；
- 列名识别：cohort / month / animals 的同义词打分（"Group"、"Month"、"N" 也能识别）；
- 没有表头时按内容识别：能解析成日期的列 → month，数字列 → animals，剩下 → cohort；
- 值解析：`2027-09-01`、`01.09.2027`、`September 2027`、`Sep 2027`、`2027-09`、
  Excel 序列号（46388）、`20270901`、德语月份（März/Mai/Oktober…）、带千分位的数字；
- 预览 + 列映射下拉框，确认后 Replace / Append（按 cohort+month 去重）。

### 4.2.2 品系维护（Maintenance tab）

2026-12-09 新增，独立 tab，不改动原有计算：

- 每条线输入：breeding pairs、replace every (months)、litter size、survival；
- 计算每个 replacement cycle 需要的 pups / litters / surplus / cages，
  Cre 线另算 WT partner 数；
- 12/24 个月 replacement calendar：M0 建对、M1 产仔、M2 断奶、M6 配替换、M7 替换仔出生、M8 退休换新；
- 风险提示：pairs < 2、Cre 剩余过多、WT 来源。

默认两条线各 2 对、8 个月换一次：
Cre ≈ 17.8 pups / 4.0 litters per cycle，7 cages；Ai162 ≈ 8.9 pups / 2.0 litters，5 cages。

### 4.2.3 配种窗口（setup window）

2026-12-08 新增。表格现在同时给出 DOB window、**Setup window** 和 **Set up by**：

| Cohort | DOB window | Setup window | Set up by |
|---|---|---|---|
| September 2027 | 23 Jun – 05 Aug | 03 Jun – 13 Jul | 13 Jul 2027 |
| October 2027 | 23 Jul – 05 Sep | 03 Jul – 13 Aug | 13 Aug 2027 |

`Mating lag (d)`（默认 3 天）表示配种到受孕的预留时间，窗口因此比 DOB 窗口窄 3 天。
页面会显示最早配种日和最早截止日，并在窗口过窄时警告。

### 4.3 默认 A/B 的结果（与 slide 完全对齐）

| | Project A（自繁） | Project B（外购） |
|---|---|---|
| 需求 | 24（12/4/4/4） | 36（6/月，7–12 月） |
| planning target | 28.8（+20% buffer） | — |
| 窝数 | **17** | 0 |
| pups planned | **76.5** | 0 |
| 峰值 dam | **8**（9 月） | — |
| 预期可用 | **30.6** | 36 |
| licence | 24 / 60 | 36 / 80 |
| 首个下单日 | — | **20 May 2027** |

Summary 同时给出共享手术量：

```
Sep 2027  A 12 + B 6 = 18  vs capacity 17.1  → OVER，提示移动 1 只
```

（我的 slide 里是移动 2 只留缓冲；工具按数学最小值提示 1 只，两者不矛盾。）

---

## 5. 怎么运行 v2

```bash
cd scripts/EDA/mouse_breeder_calculator
streamlit run app.py
```

- 每个 project 一个 tab：改 source、参数、需求表，实时出结果。
- 左侧 **Add project** 可加到任意多个（C、D…），新项目默认 Vendor。
- **Summary** tab：共享手术量、licence、colony load。
- 每个 project 可下载 CSV。

测试：

```bash
python -m pytest test_app.py -q
```

---

## 6. v2 仍然不建模的部分（面试时要说清楚）

1. **Cage / 笼位**：只给 dam 数，不换算笼数（1 trio = 1 cage 需另配）。
2. **Sex split**：仍假设 50:50，只做 `expected usable / 2` 的提示，不按性别分配。
3. **Dam 时间表**：给“峰值 dam”和“若全部重叠的 dam 总数”，不排每只 dam 的配种/断奶日期。
4. **Vendor 产能 / 实际到货波动**：只按 lead time 反推下单日。
5. **Licence 计数规则**：breeding stock、surplus 如何计入，仍需与 Tierschutzbeauftragter 确认。
6. **持久化**：刷新页面会丢（session_state），只能导出 CSV。

---

## 7. 建议

- 面试演示用 **v2**；v1 保留作历史，不要在同一场里展示两个版本。
- 如果还要继续做，优先级：
  1. CSV/Excel 导入导出（接 SoftMouse 导出）；
  2. sex split（每 cohort 指定 M/F）；
  3. cage 换算；
  4. licence counting rules（按机构口径配置）。
