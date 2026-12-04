# NX 自动备份 / NX Part Backup

给 Siemens NX 用的**后台自动备份外挂**。不保存、不改写你正在编辑的图档，只在后台把每个已打开图档的几何导出成独立的 `.prt`，放到按日期分好的备份目录里。

当前版本 **3.6**，实测环境 NX 2606（x64），代码按 NX Open C API 编写，设计上兼容 UG 6.0 及以上。

```
NX 菜单栏 → NX Backup → Backup Settings...   设置间隔 / 目录 / 保留天数
                        Back Up Now          立刻备份一次
```

---

## 为什么用它

NX 自带的保存没有「后悔药」：一旦保存覆盖了文件，之前的状态就没了。而手工另存为又会打断思路，还容易忘。

这个工具解决的是同一件事的三面：

| 痛点 | 做法 |
|---|---|
| 怕误保存、想回退到几小时前 | 后台定时导出，每天一个文件夹，每个图档保留最后一版 |
| 导出会污染当前编辑状态 | 走 NX「导出部件」，原图档**不保存、不关闭、不改路径**，Ctrl+Z 历史不受影响 |
| 备份时 NX 卡住 | 只导出真正改动过的图档；开跑前 3 秒先弹通知；图档之间留间隙 |

---

## 核心特性

### 1. 绝不改写原文件

备份用的是 NX 的 **File → Export → Part**（`UF_PART_export_with_options`），参数为：

| 选项 | 值 |
|---|---|
| 部件规格 | 新的（`new_part = TRUE`） |
| 导出对象 | 所有对象 |
| 特征参数 | 保留所有参数（`UF_PART_maintain_all_params`） |
| 表达式 | 复制被引用项（`UF_PART_copy_exp_deeply`） |

导出是**把几何复制到新文件**，原图档既不保存也不关闭。已在 NX 2606 上实测：导出前设一个撤销标记，加一个块（不保存），再导出——撤销标记 ID 不变，`Ctrl+Z` 仍能退回加块之前，原 `.prt` 的字节内容和修改时间也都不变。

### 2. 隐藏的东西一样备份

很多人担心「关了图层、隐藏了对象，备份里就没了」。这里不会。

对象收集走的是 `UF_OBJ_cycle_all`，遍历的是**图档数据库**，不是屏幕上看得见的部分：

- 被隐藏的实体、曲线、点
- 放在关闭图层上的对象
- 滚到屏幕外、缩放到看不见的对象
- 没有参数的体、无参片体、直接画的线和点
- 工程图里不显示但存在的几何

而且**隐藏状态本身也会带过去**：备份里的对象该隐藏还是隐藏、在哪个图层还是哪个图层，和原图档一致。`manifest.csv` 的 `hidden_objects` 列会写清这一份备份里有多少个隐藏或在关闭图层上的对象，方便核对。

> 实测方式：同一图档里放可见实体、隐藏实体、关闭图层上的实体、滚到很远的实体，以及可见线、隐藏线、关闭图层上的线、可见点、隐藏点，导出后重开逐个比对数量和隐藏/图层标记，全部一致。

### 3. 有未保存的修改也照样备份

导出读的是 NX **内存里**的模型，不是磁盘上的旧文件。所以即使你改了还没保存，备份里也是改动后的状态。`manifest.csv` 的 `unsaved_edits` 列会标出哪些图档当时有未保存修改。

### 4. 只导出改动过的（v3.3 起）

以前每一轮都要把会话里所有图档重新导出一次，哪怕只改了一个。现在：

```
每轮开始前先比对磁盘指纹（修改时间 + 文件大小）
  ├─ 与上一轮一致且上轮已归档  → CreateHardLinkW 把旧备份链到新日期目录
  │                               （跨卷时降级为 CopyFileW）
  └─ 有任何差异                → 正常导出
```

判断非常保守——只要满足以下任一条就**重新导出**，绝不拿旧备份冒充新状态：

- 图档有未保存的修改
- 磁盘上的文件被动过
- 上一轮这个图档导出失败过
- 上一版备份文件被删了

实测（NX 2606，两个图档）：全量导出 **0.164s** → 无改动轮 **0.000s**（0%）→ 只改一个 **0.019s**（11.3%）。

### 5. 开跑前 3 秒先通知（v3.4 起）

自动备份真正动手之前 3 秒，弹一条 Windows 通知：

> **NX 自动备份即将开始**
> 将在 3 秒后开始备份已打开的图档（N 个需要导出）

看到这条通知，就知道接下来那一下停顿是备份造成的，不是 NX 出问题。通知弹出后**再等满 3 秒才开始导出**，不会提前动手。

- 备份设置窗口的状态栏同步显示「已通知，约 N 秒后开始备份」
- 手动点「立即备份」**不发通知**，点下去立刻跑——那是你主动要的
- 如果系统把气泡通知屏蔽了（组策略、专注助手、免打扰时段），`backup.log` 里一定留着 `[notice]` 那一行，事后查得到

> v3.3 曾经试过「等你停下来再做」。这个做法取消了：一直在 NX 里干活的人根本停不下来，备份会一拖再拖，真跑起来时你也不知道为什么卡。

### 6. 长时间备份不会一直冻结

一轮要导出好几个图档时，每导完一个让界面喘 1.5 秒（手动备份是 0.2 秒）。即使整个批次很长，NX 也不会连续冻结几分钟，中途回来还能点得动。

---

## 备份目录长什么样

```
<备份目录>\2026-12-04\
    plate_bak.prt              每个图档一个，原名加 _bak
    plate_bak-2.prt            同名图档自动加 -2、-3 区分
    manifest.csv               每个图档的结果
```

只有一层日期文件夹，日期下面直接就是 `.prt`。同一天里再备份一次会**覆盖**上一轮的同名文件，所以每个图档每天只保留最后一版，目录不会越堆越长。

跨天的旧日期文件夹按「保留天数」自动清理（默认 5 天）。只删本工具自己生成的 `*.prt` 和 `manifest.csv`；如果某个旧文件夹里你自己放了别的东西，**整个文件夹原样保留**。

### manifest.csv 的 status

| status | 含义 |
|---|---|
| `EXPORTED` | 正常导出 |
| `EXPORTED_ASSEMBLY_NO_STRUCTURE` | 装配体：只导出了自身几何，组件要各自备份 |
| `REUSED` | 内容未变，沿用上一版备份（没有重新导出） |
| `ASSEMBLY_NO_GEOMETRY` | 装配体自身没有几何，跳过 |
| `NO_GEOMETRY` | 图档里没有实体/片体/曲线，跳过 |
| `EXPORT_FAILED` | 失败，`error` 列写原因 |

---

## 安装

**一次安装，以后随 NX 自动启动。**

解压后双击 `NxPartBackupSetup.exe`，会弹出安装窗口，列出本机检测到的**所有** NX 安装：

```
版本        安装目录                              状态
NX 2606     D:\Program Files\Siemens\DC 2606        未安装
NX 12.0     C:\Program Files\Siemens\NX 12.0        已安装
```

勾上要装的版本，点「安装」。装好之后直接双击对应版本的 NX 图标即可，不需要任何启动脚本。

一台机器同时装几个 NX（NX 12.0 配 NX 2606、32 位配 64 位、C 盘一份 D 盘一份）很常见，所以由你勾选。只检测到一个时默认已勾好；检测到多个时默认全不勾。

**安装做了什么**（每个被勾选的版本各写一份，互不干扰）：

```
· NxPartBackup.dll + NxPartBackup.men
  → %LOCALAPPDATA%\NxPartBackup\installed\startup\   （所有版本共用这一份）

· 在该版本的 UGII\ugii_env.dat 里加一段标记块：
      USER_STARTUP                  启动时加载上面的 DLL
      UGII_CUSTOM_DIRECTORY_FILE    指向新增的菜单目录文件

· 新增 UGII\nxpartbackup_custom_dirs.dat
  用 #include 引入 NX 自带的 custom_dirs.dat，再加上本工具目录
  （你原有的其它外挂目录一个都不少）

· 在 installed-roots.txt 记下装过哪些版本
```

`ugii_env.dat` 是 NX 官方用来覆盖标准环境变量的文件（文件头自己写着 *"should be used to override any standard NX environment variables"*），NX 升小版本不会覆盖它。每个版本的原文件都会先备份到 `%LOCALAPPDATA%\NxPartBackup\install-backup\`，文件名带版本目录名，所以装第二个版本不会把第一个的备份顶掉。

如果 NX 装在 `Program Files` 下，写入需要管理员权限：程序先按普通权限试，写不进去时会问你，点「是」自动以管理员身份重开。

### 命令行（适合批处理、远程部署）

```bat
NxPartBackupSetup.exe                           打开安装窗口
NxPartBackupSetup.exe --install                 装到所有检测到的 NX
NxPartBackupSetup.exe --nx="D:\...\NX 12.0"     只装到指定目录
NxPartBackupSetup.exe --status                  只列出检测结果和状态
NxPartBackupSetup.exe --uninstall               从所有检测到的 NX 卸载
NxPartBackupSetup.exe --uninstall --nx="..."    只从指定目录卸载
```

以上任意一条加 `--quiet` 不弹窗，结果打印到控制台。

### 卸载

只针对勾选的版本：删掉标记块、`nxpartbackup_custom_dirs.dat` 和安装记录，`ugii_env.dat` **恢复到安装前字节完全一致**的内容（已实测比对）。如果还有别的版本在用那个 DLL，DLL 会留着；只有最后一个版本被卸载时才删。**备份数据和日志从来不删。**

---

## 从源码构建

### 依赖

- Windows，Visual Studio 2022（MSVC v143，需 x86/x64 C++ 工具集）
- Siemens NX 的 NX Open C SDK（`%UGII_BASE_DIR%\UGOPEN`，需要 `uf.h`）
- NX 8.5 及以上自带该 SDK；更早版本需单独安装 NX Open

### 构建

```bat
set UGII_BASE_DIR=D:\Program Files\Siemens\DC 2606
build.cmd x64            :: 输出 release\startup\NxPartBackup.dll + release\NxPartBackupSetup.exe
build.cmd x64 test       :: 编译并运行单元测试
build.cmd x64 sign       :: 用 Siemens 签名工具签名（需要 NX Open Author 授权）
```

`build.cmd` 会自己通过 `vswhere` 找 Visual Studio 并初始化环境，不必手动开 MSVC 命令提示符。

> **未签名版本**：NX 可能要求 *NX Open Author* 授权才能加载。正式分发建议用 `sign` 目标签名，它会在 `%UGII_BASE_DIR%` 下自动寻找 `signcpp.exe` / `nxsign.exe`。

### 测试

```bat
build.cmd x64 test
```

不需要安装 NX 就能跑。测试用一整套 mock 的 `UF_*` API 驱动真实的调度器代码，覆盖：

- 设置解析与 1.x/2.0 旧配置升级、非法值拒绝
- 备份命名、同名去重、Unicode 文件名、临时文件名不冲突
- 日期文件夹创建、发布语义、每图档每天一个备份
- manifest 内容、指纹变更检测、增量沿用（含硬链接不污染旧目录）
- 定时调度、批次推进、未变化跳过、装配体与空图档跳过、失败上报
- 保留天数清理、旧目录保护
- **3 秒通知时序**：通知先于导出、通知期间零导出、状态栏与日志

`build.cmd` 里把通知延时覆盖成 400ms（`/DNXPARTBACKUP_NOTICE_MS=400`），免得每轮测试都干等 3 秒。

源码树里的 `tests/probe*.py` 是在真实 NX 里跑的验证脚本（用 `run_journal.exe` 执行），用来确认导出参数、隐藏对象、图层状态、耗时分布等行为——它们是探针，不是单元测试，需要本机装有 NX 才能运行。

---

## 代码结构

```
src/
  backup_core.h / .cpp     与 NX 无关的核心：设置、命名、发布、指纹、沿用、清理（728 行）
  nx_part_backup.cpp       NX 侧：对象收集、导出、调度器、通知、设置对话框（1140 行）
  installer.cpp            安装程序：NX 检测、ugii_env.dat 改写、卸载还原（1239 行）
  backup_ui.rc             设置对话框资源
  installer_ui.rc          安装窗口资源
  resource.h               资源 ID

tests/
  backup_test.cpp          单元测试（mock UF API，838 行）
  balloon_probe.cpp        独立验证 Shell_NotifyIcon 通知链路
  probe*.py                真实 NX 验证探针
  make_nx_fixtures.py      生成测试用 .prt 固件

build.cmd                  构建脚本（x64/x86、test、sign）
release/startup/NxPartBackup.men   菜单定义
```

**分层原则**：所有不依赖 NX 的逻辑都放在 `backup_core`，这样单元测试能在没有 NX 的机器上完整验证。`nx_part_backup.cpp` 只负责和 NX 打交道。

### 调度器要点

调度不占线程，靠 `CreateThreadpoolTimer` 每秒往 NX 界面线程投一个消息：

```
TimerPulse (线程池线程)
    → PostMessage(kPulseMessage)
        → WindowProc (NX 界面线程)
            → Tick()
                ├─ 批次进行中 → AdvanceBatch()（一次只导一个图档）
                └─ 空闲       → StartBatch()
```

这样所有 `UF_*` 调用都发生在 NX 自己的线程上，不需要额外的线程同步。

---

## 配置与日志

都在 `%LOCALAPPDATA%\NxPartBackup\`：

| 文件 | 内容 |
|---|---|
| `settings.ini` | 设置（启用、间隔、保留天数、备份目录） |
| `state.ini` | 上一批次的指纹，用来跳过没有变化的轮次、判断能否沿用 |
| `backup.log` | 运行日志（含 `[notice]` / `[auto]` / `[manual]` / `[carry]` 标记行） |

---

## 已知限制

- **装配体只备份自身几何**。装配结构和组件引用不导出，组件需要自己也被打开、被备份。NX 明确说明对象引用和部件引用不可导出。
- **Teamcenter 管理环境下不备份**（直接拒绝，不查路径）。
- **部分加载的图档**读不到对象，本轮会明确报失败并说明原因，而不是当成空图档悄悄跳过。请在 NX 里完全加载后再备份。
- 导出要求会话里有**显示部件**。没打开任何图档时不会备份：自动轮次会等待，手动点会提示「当前会话没有已加载的图档」。
- 备份目录必须可创建，否则 NX 报 `640010 No write access`。
- 备份先写成临时文件名、成功后才改名覆盖正式备份，所以「新的」模式不会撞上 `640004 File already exists`。

---

## 版本历史

| 版本 | 主要变化 |
|---|---|
| **3.6** | 安装器自动请求管理员权限，并兼容只读的 `ugii_env.dat`；写入失败时显示具体错误码 |
| **3.5** | 安装器不再强制要求 `UGOPEN\uf.h`；NX 12 等未装 Open C SDK 头的常规安装也能正常安装 |
| **3.4** | 备份前 3 秒弹 Windows 通知，取代 v3.3 的「等用户空闲」；修正托盘图标 `NIM_SETVERSION` 调用顺序 |
| **3.3** | 增量沿用（未改动图档不重导出）、图层状态缓存、图档间留间隙 |
| **3.2** | 「装一次就好」：安装程序写入 `USER_STARTUP`，支持多版本 NX 并存 |
| **3.1** | 改用「导出部件」（新的 / 所有对象 / 保留所有参数 / 复制被引用项），隐藏对象与图层状态完整保留 |
| **3.0** | 每图档每天保留最后一版，按保留天数清理旧日期目录 |
| **2.0** | 改用 NX 导出接口，不再保存原文件 |
| **1.x** | 最早的版本：保存、复制文件 |

---

## 许可

未指定开源协议。如需使用、修改或分发，请联系仓库所有者。
