# 内置技能、白因子、支援卡与比赛离线库

本目录保存由公开页面抓取并规范化的基础目录，随源码、运行时包和安装包分发：

```text
技能：1031 条       来源 U-tools /skills
  技能图标：111 个唯一 icon_id
支援卡：575 条      来源 U-tools /supports 完整列表
  SSR：325 条／SR：102 条／R：148 条
育成马娘：278 条    来源 U-tools /cards
白因子：606 条      来源 pure-db /ja-jp/search
  共通技能因子：473
  比赛因子：37
  剧情因子：35
  其他因子：61
比赛定义：317 条    来源 U-tools ジュニア／クラシック／シニア赛程页
年度赛程：424 条
  Junior：56 条／11 个开放栏位
  Classic：163 条／24 个开放栏位
  Senior：205 条／24 个开放栏位
```

- `base-catalog.json`：可由 `CatalogService` 直接导入的规范化目录包。
- `race-definitions.json`：可由日程编辑器直接导入的比赛离线库，包含级别、赛场、草地／泥地、距离、方向、粉丝数，以及每场比赛开放的育成年份、月份和上下半月；跨年重复比赛合并为同一定义并保留多个 `program_slots`。
- `character-cards.json`：育成马娘本名、皮肤标题、角色卡编号与本地头像映射。
- `scenario-exclusive-skills.json`：人工核验的剧本专属／进化技能映射，覆盖 15 个育成剧本共 48 个专属技能；只收录明确标注为剧本提供或进化的技能，继承事件技能不纳入。
- `event-skill-references.json`：事件技能离线补充库，记录 575 张支援卡的练习提示与事件技能、278 张育成马娘卡的固有／觉醒／自带技能及角色通用／皮肤专属事件技能，以及 15 个育成剧本的 98 个普通事件技能和 48 个专属／进化技能；可运行 `scripts/fetch_event_skill_references.py` 重新生成。
- 原始 HTML 快照与运行记录位于被 Git 忽略的 `data/catalog-bot`。
- 支援卡图片位于 `data/catalog-assets/support-cards`，共 575 张；这些文件纳入源码库，使源码版测试者无需重新下载，同时也会进入运行时包和 EXE 安装包。
- 技能图标按唯一 `icon_id` 存放在 `data/catalog-assets/skill-icons/<icon_id>.webp`，共 111 个，目录项通过 `metadata.local_image` 引用；图标纳入源码库并随运行时包分发。
- 育成马娘头像存放在 `data/catalog-assets/character-cards`，共 278 张，同样纳入源码库并由安装包构建脚本一并打包。
- `data/catalog-assets` 下尚未完成的 `.part`、`.tmp` 文件会被 Git 忽略；其他账号数据库、抓取缓存、截图和运行缓存不会上传。

重新抓取技能、白因子、支援卡和三年赛程：

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -X utf8 .\scripts\fetch_catalog_bot.py --version 2026.12.30.3
```

仅更新目录、不下载图片时添加 `--skip-images`。抓取器会检查 robots.txt、缓存页面、使用 ETag／Last-Modified、限频并支持图片断点续传；正式支援卡目录来自 U-tools `/supports` 完整列表，并合并排名页中的技能表、角色等补充字段。图片步骤复用已存在卡面，只补下新增或缺失的支援卡和技能图标。

日程编辑器启动时会把 `race-definitions.json` 导入本地 SQLite，并记录内置版本；打开某年某月上半月／下半月预约栏位时，只列出该栏位开放的比赛。无赛程元数据的手动比赛定义继续作为通用自定义比赛保留。

更新育成马娘目录与头像：

```powershell
.\\.venv\\Scripts\\python.exe -X utf8 .\\scripts\\fetch_character_cards.py
```
