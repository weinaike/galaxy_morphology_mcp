# 多波段（GalfitS）星系拟合工作流 — 引擎驱动版

本流程与单波段 GALFIT 引擎流程（`src/beam/`）**完全同构**：束搜索的全部机械化职责（候选校验、去重/cells/class caps、队列老化、物理性 mech 判定、预算与终止、状态图）由代码引擎承担，编排模型只按本流程调用工具。多波段相对单波段的差异只有三点：

1. 配置格式 `.lyric`（arcsec 五元组、N 块 AGN、`.constrain` 同心约束）——由引擎的 mb 后端（`src/beam_mb/`）机械处理；
2. 单位契约——VLM 读/写**某一波段面板的 px 并标注波段**，px↔arcsec 转换由转录层完成；
3. 拟合完成后的**阶段三~五**（SED 拟合、图像-SED 联合拟合）。

**bar/lop 检测已退役（2026-11-03，与单波段 2026-10-09 的退役对齐）**：`detect_galfits_bar_lopsidedness` 不再进入任何阶段；不存在"检出 → 触发候选"的规则。所有候选（包括 bar、Fourier）一律由 VLM 在 `survey_round` 中直接读残差图生成，并提供每个成分的参数。旧工具 `generate_beam_actions`（Markdown 契约 + depth-1 触发规则）同步退役，不得调用。

**解空间（与单波段现分支一致）**：disk / bulge / bar / agn(N 块) / singlesersic，以及 **sersic_f（m=1 傅里叶载体，仅限主 disk）**——F1 可在前 N_max 次内由 surveyor 依偶极残差证据提出（见步骤 2），终止时 best 仍无 sersic_f 才走 7+1 保留槽（见步骤 4）。lens、outerdisk、edgedisk、companion 及其它傅里叶变体在解空间之外（VLM 可将其描述为未拟合残差背景，不得转为候选）。

**真源**：`beam_state/graph.json`（队列、s*、账本、verdict、决策日志、临时约束全部在图里）。`working_note.md` 不是每轮职责——需要人读的审计导出时调 `beam_export_note`。

## 阶段二：图像拟合束搜索（引擎循环）

### 步骤 0. 初始化（每星系一次）

1. `render_original(config_file=<根 .lyric>)` 渲染原图（含等照度线/掩膜/罗盘），得到开局图。
2. `beam_init(galaxy_dir, root_feedme=<根 .lyric>, mode="galfits", stage1_morphology="<你对原图的形态学自由文本判断>", candidate_generator=<"vlm"|"mcts">)`。
   - 引擎执行：`check_lyric_file` 静态门 + 严格不变量（I/P/N 块的装配完整性）双校验；逐波段测量 PSF FWHM/A_psf 与 pixscale 写入图 meta；解析根 lyric 的初值库存为 A.0。
   - **candidate_generator（持久化、不可中途漂移；默认 mcts）**：`vlm` = `survey_round` 的 VLM surveyor（读对比图，耗 VLM token）；`mcts` = 零 token 的脚本枚举器 + PUCT 选择（`mcts_round` 接管循环，**含开局**——不读任何图像；候选过同一套合法性门）。两种格式模式（galfit/galfits）都支持；调用错误的入口会 E_GENERATOR 拒绝。
   - 形态学判断就是自由文本（可含你看到的 bar/盘/核球描述），**不调用任何检测工具**，检测结论不构成候选触发条件。

### 步骤 1. 开局（与 workflow_galfit.md 同构：先出骨架 → 转录 → 才拟合）

初始状态 A.0 是**未拟合**的根（根 lyric 结构的机械拷贝，BIC=⊥）——**A.0 永不直接拟合**。

1. **Round-0 opening（开局出题）**：vlm 生成器 —— `survey_round(galaxy_dir, state_label="A.0", opening_image=<开局图>)`（surveyor 读原图 + 引擎注入的根 lyric obj0 参考参数）；mcts 生成器 —— `mcts_round(galaxy_dir, state_label="A.0")`（脚本骨架，不读图）。返回 **1–3 个排名 skeleton 候选**（每个候选用单个 `skeleton` 原语声明整份光度模型及每成分参数 `re_px / q / pa_sky_deg / dx_px / dy_px / panel_band`；字母表 = singlesersic 单独 XOR 含 disk 的 {disk, bulge, bar} 子集）。**骨架候选用数组序表达排名**（最有希望排最前），代码按 i−(K−1) 机械编码为负值 pred_bic（忽略生成器写的数值——首次拟合前不存在可信 BIC）。引擎校验（解空间/两机制/arcsec Re 链预检）后以 A.0 为父入队并返回 `next_candidate`（首位骨架）；无 verdict 结算（尚无拟合——verdict 一律在 beam_record_fit 机械结算）。obj0 参考参数是 **seeding 参考**（总量级/Re 量级/q/PA/中心的锚点），不是照抄模板；其余骨架候选带 `opening_alternate` 标记留队，构成 **opening 带段**：按排名序**机械钉在队首**，整段开局多方向（机制阶梯）在一切后续生成的候选之前执行完毕，且豁免截断与老化淘汰。
2. **首拟合（标准循环接管）**：`apply_candidate(galaxy_dir, action_id=<next_candidate>)`（转录出 `_iter1.lyric` + K≥2 时 `iter1.constrain`；骨架自带全部初值，无 gssummary 回填）→ `run_galfits_image_fitting(config_file=<_iter1.lyric>, extra_args=["--fit_method","ES"] (+ "--parconstrain","iter1.constrain"))` → `beam_record_fit(galaxy_dir, action_id=<该骨架 id>, round_status_file=<workplace>/round_status.json)`（按引用登记：`inputs.lyric` / outputs 自动嗅探；gssummary free+fixed 两段解析为 arcsec 库存，BIC 为状态指标；mech verdict 在此机械结算）→ 生成器的轮函数（`survey_round` / `mcts_round`；第一轮普通轮：入队残差驱动/脚本候选——verdict 已在 beam_record_fit 机械结算）。
   - 首拟合失败（无 summary/对比图）：骨架 seeding 已坏——不继续循环；检查 opening survey 工件、按其信息修复（或带 directives 重跑 opening survey），从 1 重来。

### 步骤 2. 主循环（在终止条件触发前持续）

```
while beam_status 显示队列非空且预算未耗尽:
    1. next = <上一次 survey_round 返回的 next_candidate>        # 引擎排序
    2. apply_candidate(galaxy_dir, action_id=next)
       → _iter{n}.lyric (+ iter{n}.constrain)；R0 复检（class caps / cells /
         临时约束）、热启动回填、默认边界集、类型强制全部由引擎完成
    3. run_galfits_image_fitting(config_file=<_iter{n}.lyric>,
          extra_args=["--fit_method","ES"] (+ "--parconstrain","iter{n}.constrain"))
    4. beam_record_fit(galaxy_dir, action_id=next,
          round_status_file=<workplace>/round_status.json)
       → 登记状态 + mech 检查（arcsec 口径）+ mech verdict 门控 + BIC 更新 s*/队列/停滞
    5. <生成器的轮函数> survey_round(galaxy_dir) / mcts_round(galaxy_dir)
       → vlm：VLM 读对比图给 1–4 候选（px + panel_band，sky-PA 罗盘；
         偶极/单侧不对称残差可提出 disk→sersic_f 的 F1 切换候选，计入 N_max）；
         mcts：脚本枚举 + 边奖励回传 + PUCT 重排（零 token，不读图）。
         引擎 schema 校验、cells/class caps/账本去重后入队
         （vlm：pred_bic 升序；mcts：PUCT 序），返回 next_candidate
    失败处置：run_galfits 异常 → beam_mark_failure(galaxy_dir, action_id)，回 1。
```

循环纪律（与单波段一致）：**拟合成功后永不跳过 survey_round**（诊断回路原则——FAIL/BIC 反升轮同样要 survey，其后续候选就是修复路径）；`survey_round` 校验重试耗尽/VLM 出错不致命——重试一次，再失败则照常登记该轮、用现有队列继续（`beam_status` 给出队首）；`termination.suspended_by_never_executed == true`（仅限预算内）时按其列出的未执行 inventory 花费队首，预算耗尽则停（未执行 inventory 不构成修复预算理由）。

### 步骤 3. 终止（任一满足即停；`beam_status` 直接给出）

- 队列空；拟合数达 N_max（默认 15）；停滞达上限（默认 3；mcts 下停滞停止禁用）。

### 步骤 4. F1 仲裁（7+1 保留槽；锁定前必做，与单波段同构）

mb 的 F1 形态是**主 disk 的 `Pa2` 类型切换 `sersic → sersic_f`（m=1）**——只有 sersic_f 能承载 F1，且只挂在 main disk 上。F1 可以在前 N_max 次拟合内由 surveyor 依偶极残差证据直接提出（计入预算）；**仅当终止时最优状态仍不含 sersic_f disk** 时执行保留槽：

1. `fourier_mode_analysis(image_file=<最优轮对比图>, source_id=<星系名>)` ——从最优残差读 m=1 初始参数（am / theta_m 热启动）。
2. `beam_enqueue_f1(galaxy_dir, amplitude=<am>, phase_deg=<theta_m>)` ——引擎在最优状态上构造重建对 `remove(disk)+add(disk, sersic_f, ...)`：拟合 disk 参数 arcsec→参考波段 px 回填、`r_in≈0.2·Re / r_out≈0.6·Re` 播种、am/theta_m 热启动；每 run 恰好一次，计数在 `n_f1_reserved`（N_max 之外）。
3. `apply_candidate → run_galfits_image_fitting → beam_record_fit(action_id=<f1 id>)` 照常执行。
4. **BIC 仲裁**：`beam_status` 比较 F1 轮与 pre-F1 最优的 BIC——改善则保留 F1 轮为新最优，否则保留原最优（拟合的 am 是报告事实，不是门限）；保留判据另有 am > 0.02 的物理性参考。保留槽永不重跑。

### 步骤 5. 收尾、物理意义分析、锁定与报告

1. **锁定核查**：`beam_status(galaxy_dir)` 复核——s* 的 verdict 为 PASS、mech 表无未处置 hard 项、同心 constrain 合规（决策日志中该轮带 `--parconstrain`）；六准则（成分识别完整、1D/2D 残差干净、参数关系物理、无过度约束、候选已生成过、指标最优）由编排模型对照图与归档直接核查。任一核查失败 → 以 `survey_round(directives="<修复约束文本>")` 开定向修复轮（预算内；计数持续）。`beam_grant_repair_budget` **仅限用户指示**——编排模型不得自行调用（单波段实证 0/5 次自行授予改善过最优）；预算耗尽仍有核查失败时，报告失败项交用户决定。
2. **物理意义分析**：按 CLAUDE 系统消息的"Physical-meaning analysis"逐参数复核 s* 每个成分（mb 单位为 arcsec/sky-PA；N 块 AGN 的坍缩核球替换规则同单波段 psf）。任何非物理情形 → 同上以 directives 修复轮处理。
3. **奥卡姆剃刀（仅 AGN/F1 适用）**：s* 含 AGN 且 ΔBIC（gssummary BIC）< 10 → 以 `remove(AGN)` 为最高优先候选开验证轮（BIC 变差则保留）；F1（sersic_f disk）拟合 am > 0.02 即物理有效，**禁止以 BIC 为由移除**，仅在发散/非物理时验证移除。重启累计计入 N_max。
4. **审计导出**：`beam_export_note(galaxy_dir)`（人读的多分支审计记录）。
5. **报告写作**：用 `write_file` 把结论写入当前星系目录 `analysis_report_<星系名>.md`。**骨架（规范性硬要求——五个一级标题按此措辞与顺序逐字出现，下游按标题定位）**：
   1. `## Generation time`——日期时间。
   2. `## Preprocessing information`——掩膜说明与背景设定（mb：sky 为 I 块固定值，不参与拟合）。
   3. `## Iteration log`——按束图多分支结构组织（可用 `beam_export_note` 渲染）：每分支每轮的成分增删证据（多模态视觉判断记录）、参数分歧与回滚、被截断候选、跨分支决策。
   4. `## Best-result locking analysis and result`——锁定理由、最终采用参数表（arcsec 结构参数 + 每波段星等 + am/theta_m 当有 F1）、物理诠释。
   5. `## Attachment index`——最优轮的 `output/` 子目录路径、最终 `_iter{n}.lyric`、最终 `all_bands_comparison.png` 路径。
   文档最后必须以一个围栏 ```json 块结尾（规范性 schema，下游按字段解析）：
   ```json
   {"best_turn":"<最优轮 output/ 子目录名，如 20261103_170350__iter1>","components":["<物理成分数组>"],"galaxy_type":"edge-on/face-on/elliptical"}
   ```
   - `best_turn`：**字符串**，`output/` 下的子目录名（非完整路径、非 lyric 名）；
   - `components`：**字符串数组**，每成分一项，取自固定词汇 `[Disk,Bulge,Bar,Agn,Companion,Fourier,SingleSersic,Lens,OuterDisk]`（F1 = sersic_f disk 记作 `Fourier`）；
   - `galaxy_type`：`edge-on` / `face-on` / `elliptical` 之一。

### 诊断回路原则（引擎保证，编排模型知悉）

每一轮成功拟合都会无条件触发一次 survey_round（VLM 视觉诊断是核心回路，与 BIC 升降无关——BIC 反升常是初始化次优，残差携带修正方向）。VLM 侧的修复菜单：物理性 FAIL → 至少一个修复候选（Re 链反置 → RECLASSIFY；通量存在性下限 → remove/mag 再分配；bar_identity → reclassify(bar→bulge)，仅当残差证有时追加更大 Re 的 add(bar)；μ0 反置 → mag 再分配或身份重标识）。机制见 `beam_survey_prompt_galfits.md`。

## 阶段三~五：SED 拟合与联合拟合（多波段独有；**前置条件：步骤 5 的 analysis_report 已写入**）

**硬门（引擎强制）**：`run_galfits_sed_fitting` 在星系目录无 `analysis_report_<星系名>.md` 时直接拒绝——图像拟合阶段未闭环（报告是规范性交付物，下游按其骨架/JSON 解析）。先完成步骤 5 的锁定核查与报告写作，再进入本阶段。

1. **阶段三（SED 拟合）**：`run_galfits_sed_fitting(config_file=<锁定轮的 .lyric>, image_fitting_workplace=<锁定轮 output 目录>, extra_args=["--fit_method","ES"])`——基于最优图像拟合结果做 SED 拟合，产出用于联合拟合的新 lyric；引擎同时把 best state 的同心 `iter{n}.constrain` 原样拷入新工作区（结构未变、组件未改名，直接复用；返回 `constrain_carried` 字段）。
2. **阶段四（联合拟合）**：`run_galfits_image_sed_fitting(config_file=<阶段三返回的新 lyric>, extra_args=["--fit_method","ES"])`——同心约束由引擎自动附加（工作区内同轮 constrain 优先；显式传 `--parconstrain` 时以显式为准），无需编排模型手动传递。
3. 两阶段不进入束搜索空间（结构已锁定，只做 SED 自由度）；若联合结果暴露结构问题，回到阶段二以 directives 方式开修复轮。

## 常量与注意（引擎行为，编排模型不必干预）

- 预算：N_max=15、stagnation=3、W=5、class caps a=2 / b=int(0.6·N_max) / c=int(0.8·N_max)（多样性份额；默认 15 → 2/9/12）、修复预算上限 4（可在 beam_init 覆盖）。
- 单位：引擎库存 arcsec；digest 展示 arcsec + 参考波段 px + 每波段星等；VLM 任何 px 值必须带 panel_band。
- `--readsummary` 禁用（只解析自由参数段）；热启动由转录层从 gssummary 全段回填。
- lyric 五元组永不允许 min==max（非退化区间写法，`check_lyric_file` 强制）。
- 图像/PSF/掩膜文件须在星系主目录（旧绝对路径按 basename 回落）。

## 运行配置（prompt 调用参数；空/0 = 引擎默认）

- candidate_generator：`{candidate_generator}` —— "vlm" 或 "mcts"（空 = mcts）。**原样**传给 `beam_init(candidate_generator=...)`。mcts 下本流程中所有 `survey_round` 一律换成 `mcts_round`（**含开局**——不读任何图像）；此时调 survey_round 会按设计以 E_GENERATOR 拒绝。
- n_max：`{n_max}` —— 拟合预算（≈ 主循环轮数；默认 15）。> 0 时传 `beam_init(n_max=<值>)`。
- stagnation_max：`{stagnation_max}` —— 提前停止阈值（默认 3）。> 0 时传 `beam_init(stagnation_max=<值>)`。vlm 生成器下加大轮数（15/30）通常需同步调大（如 = n_max），否则停滞停止会远早于预算触发；mcts 下停滞停止已禁用（忽略此值），n_max 单独决定轮数。

## 待分析星系

{argument}
