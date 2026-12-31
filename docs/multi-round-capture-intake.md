# 多轮任务实机截图归档清单

原始截图保存在本地 `data/reference-captures/uma-multiround/`，文件哈希、尺寸和页面映射记录在同目录的 `capture-manifest.json`。截图可以分批、乱序提供；归档时按画面内容判断页面，不按提交顺序判断。

当前已收到 `batch-01` 至 `batch-08`，共 55 张，尺寸均为 `1890×1094`。截图包含 Windows 标题栏和窗口边框，与项目现有 `data/reference-captures/uma/` 的参考截图形式一致，因此保留原件，等构建多轮素材包时再统一确定客户区裁切规则。

运行时的 `ViewportGuard` 基线来自 `DeviceBackend.get_viewport_geometry()`，即当前实际游戏客户区尺寸，不要求固定分辨率。原始截图尺寸只用于归档和后续裁切，不会直接作为运行时基线。

## 已确认的界面合并

| 页面 | 共用界面 | 处理约定 |
|---|---|---|
| `TRAINING_PREPARATION`、`SCENARIO_SELECT` | 游戏内均为“シナリオ選択”界面 | 保留两个逻辑页面类型兼容现有处理器；页面分类以 `SCENARIO_SELECT` 为主，共用 `scenario_select.png` |
| `FINAL_CONFIRM`、`TRAINING_START` | 游戏内均为“最終確認”界面，含“育成開始！”按钮 | 页面分类以 `FINAL_CONFIRM` 为主，共用 `final_confirm.png` |

## batch-01 归档结果

| 归档文件 | 游戏画面 | 逻辑 `PageKind` | 状态 | 说明 |
|---|---|---|---|---|
| `scenario_select.png` | シナリオ選択 | `SCENARIO_SELECT`、`TRAINING_PREPARATION` | 已归档 | 横屏常驻右侧菜单展开 |
| `training_character_select.png` | 育成ウマ娘選択 | `TRAINING_CHARACTER_SELECT` | 已归档 | 横屏常驻右侧菜单展开 |
| `inheritance_formation.png` | 継承ウマ娘選択 | `INHERITANCE_FORMATION` | 已归档 | 当前继承编成和因子一览 |
| `inheritance_formation_save_recall_dialog.png` | 編成保存・呼び出し | `INHERITANCE_FORMATION` | 已归档 | `recall_slot()` 的中间界面，不是独立 `PageKind` |
| `support_confirmation.png` | サポート編成 | `SUPPORT_CONFIRMATION` | 已归档 | 支援卡编成确认画面 |
| `final_confirm.png` | 最終確認 | `FINAL_CONFIRM`、`TRAINING_START` | 已归档 | 含“育成開始！”按钮 |
| `tp_shortage_prompt.png` | TP 不足确认弹窗 | `TP_SHORTAGE_PROMPT` | 已归档 | 含“回復する”按钮 |
| `tp_recovery_list.png` | TP 回復列表 | `TP_RECOVERY_LIST` | 已归档 | `タフネス30` 行可见 |
| `tp_quantity_confirm.png` | TP 回復数量确认 | `TP_QUANTITY_CONFIRM` | 已归档 | 使用 1 个的状态 |

## batch-02 归档结果

| 归档文件 | 游戏画面 | 逻辑 `PageKind` | 状态 | 说明 |
|---|---|---|---|---|
| `alarm_skill_description_off.png` | スキル獲得，说明省略 OFF | `SKILL_SELECTION` | 已提供／待标定 | 用于识别说明省略 OFF 和点击开关；不按说明文本状态解析技能列表 |
| `alarm_skill_description_on.png` | スキル獲得，说明省略 ON 紧凑列表 | `SKILL_SELECTION` | 已提供／待标定 | 闹钟技能页的标准读取布局；解析技能名、价格、提示等级、已学／可选状态 |

闹钟技能读取器以“説明省略 ON”的紧凑列表作为正式解析布局。OFF 状态只用于判断是否需要点击开关，切换并确认 ON 后才读取技能列表。结局技能使用独立的 `EndingSkillPage` 契约；其 OFF／ON 截图已由 `batch-03` 补齐。

## batch-03 归档结果

| 归档文件 | 游戏画面／状态 | 逻辑 `PageKind` | 说明 |
|---|---|---|---|
| `alarm_failure_race_result.png` | 4 着比赛结果，含コンティニュー | `ALARM_FAILURE` | 闹钟重赛入口 |
| `alarm_dialog_continue.png` | コンティニュー确认弹窗 | `ALARM_DIALOG` | 含スキル獲得与コンティニュー按钮 |
| `completion_confirm_main.png` | 育成完了確認主画面 | `COMPLETION_CONFIRM` | 含スキル与育成完了入口 |
| `completion_confirm_choice.png` | 指定因子完成／直接完成选择弹窗 | `COMPLETION_CONFIRM` | 最终选择子状态，不新增 `PageKind` |
| `ending_skill_description_off.png` | 结局技能页，说明省略 OFF | `SKILL_SELECTION` | 结局技能读取素材 |
| `ending_skill_description_on.png` | 结局技能页，说明省略 ON 紧凑列表 | `SKILL_SELECTION` | 结局技能紧凑布局 |
| `factor_confirm.png` | 因子指定確認 | `FACTOR_CONFIRM` | 含变更与决定 |
| `factor_selection_default.png` | 因子選択，第一顺位可选主状态 | `FACTOR_SELECTION` | 第一顺位不可选状态暂缓，后续自行补拍 |
| `awakening_selection_unselected.png` | 覚醒スキル進化選択，未选择 | `AWAKENING_SELECTION` | 马娘自身金色技能进化 |
| `awakening_selection_selected.png` | 覚醒スキル進化選択，已选择 | `AWAKENING_SELECTION` | 选中进化项后的状态 |
| `awakening_confirm.png` | スキル進化確認 | `AWAKENING_CONFIRM` | 进化确认弹窗 |
| `result_rank_reveal.png` | 育成ランク揭示 | `RESULT_REWARD` | 结算推进页面 |
| `regained_factor_entry.png` | 因子選択入口，含次へ | `REGAINED_FACTOR_SELECTION` | 元因子候选读取入口状态 |
| `regained_factor_scroll_01.png` | 再獲得因子6 第 1 屏 | `REGAINED_FACTOR_SELECTION` | 连续滚动序列 |
| `regained_factor_scroll_02.png` | 再獲得因子6 第 2 屏 | `REGAINED_FACTOR_SELECTION` | 与上一屏底部两行重叠 |
| `regained_factor_scroll_03.png` | 再獲得因子6 第 3 屏 | `REGAINED_FACTOR_SELECTION` | 与上一屏底部两行重叠 |
| `regained_factor_scroll_04.png` | 再獲得因子6 第 4 屏 | `REGAINED_FACTOR_SELECTION` | 与上一屏底部两行重叠 |
| `regained_factor_confirm.png` | 因子選択確認 | `REGAINED_FACTOR_SELECTION` | 元因子选择确认子状态，不新增 `PageKind` |
| `uma_detail.png` | ウマ娘詳細 | `UMA_DETAIL` | 新种马详情 |
| `title_popup.png` | 獲得二つ名 | `TITLE_POPUP` | 称号获得弹窗 |
| `result_summary.png` | 育成結果汇总 | `RESULT_REWARD` | 最终评价与战绩 |
| `result_fans_reward.png` | 獲得報酬，粉丝／亲爱度 | `RESULT_REWARD` | 结算奖励页面 |
| `result_items_reward.png` | 獲得報酬，道具 | `RESULT_REWARD` | 结算奖励页面 |
| `event_point_reward_01.png` | 獲得報酬，活动积分 | `EVENT_REWARD` | 活动奖励页面 |
| `event_reward_popup.png` | イベント報酬道具弹窗 | `EVENT_REWARD` | 活动奖励子状态 |
| `event_point_reward_02.png` | 獲得報酬，活动积分后续画面 | `EVENT_REWARD` | 活动奖励页面 |
| `completion_popup.png` | 育成完了最终弹窗 | `COMPLETION_POPUP` | 含ホームへ与もう一度育成する |

## 觉醒技能进化规则

- 育成马娘自身持有两个金色技能；对应条件达成后均可选择进化，觉醒 5 时固定为这两个金色技能。
- 自身金色技能进化处理后，页面继续处理剧本提供的通用金色技能进化。
- 剧本提供的可进化金色技能有多个候选，最多从中选择 2 个进化。
- 没有学习可进化金色技能时，对应进化页面不会出现；角色和剧本均无候选时，进化页面整体跳过并直接进入后续流程。
- `awakening_selection_*` 覆盖角色自身进化页；`scenario_skill_evolution_selection_selected.png` 覆盖剧本通用金色技能进化选择页。两者共用 `AWAKENING_SELECTION`，读取器按页面标题切换复选框纵向布局，并继续按 0～N 个进化页面循环，不把“没有进化页面”视为异常。
- 剧本技能进化选择达到本轮上限时显示“これ以上選択できません”；该提示不新增页面类型，已选项仍由复选框绿色状态识别。
- `scenario_skill_evolution_confirm.png` 覆盖同一确认页同时列出角色自身与剧本技能进化结果的状态，继续使用 `AWAKENING_CONFIRM`，无需新增确认页面类型。

## 元因子连续截图约定

- `regained_factor_scroll_01.png` 至 `regained_factor_scroll_04.png` 属于同一次 `再獲得因子6` 选择。
- 相邻截图保证“下一屏顶部两行与上一屏最下方两行相同”，用于后续 OCR 行去重和候选组拼接。
- 序号 `01..04` 表示从上到下的读取顺序，不能打乱。

## batch-04 归档结果

| 归档文件 | 游戏画面／状态 | 逻辑页面 | 说明 |
|---|---|---|---|
| `final_confirm_auto_off_baseline.png` | 最終確認，自動設定 OFF | `FINAL_CONFIRM` | 配置训练员能力前的对照状态 |
| `trainer_ability_auto_settings_top.png` | 自動発動設定顶部 | `FINAL_CONFIRM.prepare_trainer_ability()` | 能力列表、复选框、时间与确定区域 |
| `trainer_ability_auto_settings_scroll_mid.png` | 自動発動設定滚动中间态 | `FINAL_CONFIRM.prepare_trainer_ability()` | 与顶部和底部能力行重叠 |
| `trainer_ability_auto_settings_scroll_bottom.png` | 自動発動設定滚动到底部 | `FINAL_CONFIRM.prepare_trainer_ability()` | 最后 4 个能力、时间与 OK 按钮可见 |
| `final_confirm_auto_on.png` | 最終確認，自動設定 ON | `FINAL_CONFIRM` | 返回后自动设定 ON、4 个能力与消耗 11pt 可见 |

训练员能力设置滚动序列按 `top → mid → bottom` 归档。顶部包含前 4 个能力并露出第 5 个能力标题；中间与底部保留重叠能力行，底部完整覆盖后 4 个能力。多轮任务运行路径只需要最终确认状态、默认弹窗顶部和返回后的 ON 状态；中间／底部滚动图和能力详情保留作参考，不需要业务处理器读取或调整能力与时长。

## batch-05 归档结果（Auto 启动链）

| 归档文件 | 游戏画面／状态 | 逻辑页面 | 说明 |
|---|---|---|---|
| `opening_story_skip.png` | 育成开始剧情，右下方快进按钮可见 | `TRAINING_OPENING_SKIP` | 点击右下方快进按钮后进入 `opening_event_shortening_settings.png` |
| `opening_event_shortening_settings.png` | イベント短縮設定 | `TRAINING_OPENING_SKIP` | 全部事件短缩与未读事件不短缩状态，含決定按钮 |
| `race_schedule_recall_confirm.png` | マイローテ呼び出し確認 | `RACE_SCHEDULE_RECALL_CONFIRM` | 预设比赛日程呼出确认，含決定按钮 |
| `race_schedule_recall_complete.png` | レース予約完了 | `RACE_SCHEDULE_RECALL_CONFIRM` | 呼出完成提示，含閉じる |
| `training_main_before_auto.png` | 育成主画面，Auto 尚未启动 | `TRAINING_MAIN` | おまかせ按钮可见 |
| `auto_plan_dialog.png` | おまかせ育成方案对话框 | `AUTO_PLAN_DIALOG` | 已有选中方案，含開始按钮 |
| `training_main_auto_started.png` | おまかせ育成开始提示与运行状态 | `TRAINING_MAIN` | Auto 启动成功验证状态 |

开局处理顺序为：进入开场剧情 → 点击右下角快进按钮 → 在イベント短縮設定点击決定 → 在マイローテ呼び出し確認点击決定 → 在レース予約完了弹窗点击閉じる。两个后续确认分别归入对应页面动作，不新增独立 `PageKind`。

## batch-06 归档结果

| 归档文件 | 游戏画面 | 逻辑 `PageKind` | 状态 | 说明 |
|---|---|---|---|---|
| `evolution_result_animation.png` | スキル進化！／TAP | `EVOLUTION_RESULT_ANIMATION` | 已提供／待标定 | 技能进化确认后的点击推进动画；点击后进入 `RESULT_REWARD`（育成ランク） |

## batch-07 归档结果

| 归档文件 | 游戏画面 | 逻辑 `PageKind` | 状态 | 说明 |
|---|---|---|---|---|
| `skill_acquire_confirm.png` | スキル獲得確認 | `SKILL_ACQUIRE_CONFIRM` | 已提供／待标定 | 批量学习前的技能确认弹窗，含スキル獲得按钮 |
| `skill_acquire_complete.png` | スキル獲得完了 | `SKILL_ACQUIRE_COMPLETE` | 已提供／待标定 | 技能获得完成弹窗，显示已获得技能与閉じる按钮 |

## batch-08 归档结果（剧本技能进化）

| 归档文件 | 游戏画面 | 逻辑 `PageKind` | 状态 | 说明 |
|---|---|---|---|---|
| `scenario_skill_evolution_selection_selected.png` | シナリオスキル進化選択 | `AWAKENING_SELECTION` | 已提供／待标定 | 剧本通用金色技能进化选择；当前进化项已勾选并显示“これ以上選択できません”上限提示 |
| `scenario_skill_evolution_confirm.png` | スキル進化確認 | `AWAKENING_CONFIRM` | 已提供／待标定 | 同一确认页同时列出角色自身与剧本技能进化结果，沿用现有决定按钮流程 |

## 后续待补清单

| # | 页面／阶段 | 逻辑页面或用途 | 需要的截图状态 | 优先级 |
|---:|---|---|---|---|
| 1 | 指定因子第一顺位不可选状态 | `FACTOR_SELECTION` 备选状态 | 暂缓，后续实际遇到时自行补拍；当前已有第一顺位可选主状态 | 可选 |
| 2 | 闹钟重赛获得一位结果 | `ALARM_REMATCH_FIRST` | 自然遇到时补拍；用于验证重赛成功后的切回 | 可选 |
| 3 | 温泉事件 | `HOT_SPRING_EVENT` | 已补现场客户区截图并启用锚点、分类与两次 SKIP 超速跳过处理器 | 已完成 |

首期必须截图已全部补齐。指定因子不可选状态、闹钟重赛一位结果和温泉事件均不阻塞首期搭建。

## 再育成与过渡页面约定

- 最终 `COMPLETION_POPUP` 中点击“もう一度育成する”后，游戏返回 `SCENARIO_SELECT`。下一轮必须从剧本选择开始，重新执行剧本、育成马娘、支援卡、继承、最终确认、开局跳过、比赛日程确认和 Auto 启动流程，而不是直接等待 Auto。
- 批量学习技能的标准流程为：技能选择页确认选择 → `SKILL_ACQUIRE_CONFIRM` 点击スキル獲得 → `SKILL_ACQUIRE_COMPLETE` 点击閉じる → 返回原技能页或闹钟确认框；`acquire()` 页面动作负责完整推进并确认页面稳定。
- 技能进化确认后，`AWAKENING_CONFIRM` 返回 `EVOLUTION_RESULT_ANIMATION`；页面适配器 `advance()` 点击 TAP 推进，重新观察到 `RESULT_REWARD`（首屏为“育成ランク”）后才算完成。

后续批次只需要保留完整原始截图；我会按画面内容命名、验证尺寸和哈希，并更新本清单与 `capture-manifest.json`。

## 离线回放基线

- 命令：`.venv\Scripts\python.exe scripts\offline_replay.py task-pages data\reference-captures\uma-multiround`
- 结果：55 张截图全部命中清单页面类型，0 未知、0 错误。
- 回放使用 `uma-task-ui-2026.12.31.7`，并自动按 `runtime_client_crop` 裁掉参考截图中的 Windows 标题栏。
