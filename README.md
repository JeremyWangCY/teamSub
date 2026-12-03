<p align="center">
  <strong>简体中文</strong> · <a href="./README_EN.md">English</a>
</p>

<p align="center">
  <img src="./docs/readme/hero-zh.svg" width="100%" alt="TeamSub — 读取 Teams／飞书已显示在屏幕上的实时字幕，边看边译">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-4263EB" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/python-3.12-2B4FA3" alt="Python 3.12">
  <img src="https://img.shields.io/badge/version-0.3.0-25804A" alt="v0.3.0">
  <img src="https://img.shields.io/badge/license-MIT-60636A" alt="MIT">
</p>

通过 Windows UI Automation 读取 Teams／飞书**已经显示在屏幕上**的实时字幕，不截图、不 OCR、不修改会议客户端本体。字幕可搜索、按发言人筛选，可按会议主题翻译成 13 种语言，并导出 Markdown 或双语 SRT。

<p align="center">
  <img src="./docs/readme/section-01-zh.svg" width="100%" alt="01 · 安装">
</p>

普通用户从 [Releases](https://github.com/JeremyWangCY/teamSub/releases/latest) 下载 `TeamSub-Setup-版本号.exe`，无需 Python 或管理员权限。默认安装到 `%USERPROFILE%\Apps\TeamSub`，配置与会议记录在升级和卸载时保留。

源码运行需要 Python 3.12 与 Tkinter：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

<p align="center">
  <img src="./docs/readme/section-02-zh.svg" width="100%" alt="02 · 怎么读字幕">
</p>

<p align="center">
  <img src="./docs/readme/pipeline-zh.svg" width="100%" alt="读取链路：会议客户端渲染字幕 → 无障碍树读取 → 碎句合并与翻译 → 悬浮字幕条与历史会议">
</p>

使用只有三步：在会议客户端打开实时字幕（Teams：更多 → 语言和语音 → 打开实时字幕），启动 TeamSub 选择会议模式，需要翻译时在**设置 → 服务**填引擎、地址、模型和密钥。

| 环节 | 行为 |
|---|---|
| **读取** | 走无障碍树拿到字幕结构与参与者列表，自动区分发言人与正文，延迟通常在 1 秒以内 |
| **碎句合并** | 同一人 + 间隔短 + 上一条没有句末标点，就把续写折成一条；改写就地替换 |
| **悬浮字幕条** | 无边框圆角小窗，可拖动缩放；最小化主窗口时自动切到它，滚动保留最近 40 条 |
| **断行** | 按中文禁则排：标点不占行首、西文词不拆 |
| **空状态** | 区分「等待字幕」（附开启路径）、「已清屏」与「没有匹配的字幕」 |

<p align="center">
  <img src="./docs/readme/section-03-zh.svg" width="100%" alt="03 · 翻译与主题">
</p>

翻译默认关闭。可选「A ⇄ B 互译」或「全部译成 X」，语言选择器支持搜索。

- **主题**：领域说明 + 译名对照（每行 `原文=译文`），支持 JSON 导入／导出。OpenAI 兼容引擎会把当前主题放进每次请求的 system 提示词，模型优先采用对应译名。DeepL 与 Azure 适配器暂未接入这两项。
- **思考强度**：默认 `自动`（不改动请求）。选关／低／中／高后按候选字段顺序试探上游，被「不认识这个参数」拒绝就换下一个；点「检测」可把实际可用的字段记进配置。
- **补译**：在会议记录里补译缺失内容，开始前单独选择这次的翻译方向和主题，查看进度、已保存与失败条数。
- **导出**：Markdown、SRT、纯文本，可选原文／译文／对照。导出用快照，不受当前搜索筛选影响。

<p align="center">
  <img src="./docs/readme/section-04-zh.svg" width="100%" alt="04 · 数据与隐私">
</p>

| 项 | 说明 |
|---|---|
| **读取范围** | 只读屏幕上已经显示的字幕，不录音、不截屏、不触碰会议音频 |
| **存储位置** | 默认在程序目录：`appconfig.json` 保存设置，`captions/` 保存会议记录；可用 `TEAMSUB_DATA_DIR` 指向别处 |
| **记录格式** | 每场会议一个文件，SQLite 是结构化事实源，Markdown 是可读投影，按 ID 更新并原子替换 |
| **翻译外发** | 开启翻译后，字幕原文与所配置的上文会发送到你自己填写的翻译服务 |
| **密钥** | API Key 用 Windows DPAPI 加密存在本机，换机器或换 Windows 账户都解不开 |
| **更新检查** | 只向 GitHub 公开 Release API 与官方资源域名请求，不读取翻译配置、密钥和会议记录 |

> 不要把自己的 `appconfig.json`、`cache/`、`captions/` 提交到任何公开仓库。

---

<details>
<summary><strong>已知限制</strong></summary>

- 依赖会议客户端的无障碍树结构。**客户端升级后控件类名可能变化**，届时需要更新对应的读取实现；升级后建议先确认字幕仍能被读到。
- 只读取客户端已经渲染出来的字幕，客户端不显示的内容读不到。
- 翻译质量取决于所选模型与主题描述，离线测试无法代替真实会议验收。

</details>

<details>
<summary><strong>打包与发布</strong></summary>

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\build_exe.bat                    # 产物 dist\TeamSub.exe，结束时打印 SHA256
.\build_installer.ps1 -IsccPath 'C:\Program Files\Inno Setup 7\ISCC.exe'
```

单文件模式首次启动会先解压到临时目录（约 2–5 秒）。**配置、会议记录、日志都保存在 exe 同目录**，所以要给它一个固定的文件夹。Release 中提供 `SHA256SUMS.txt`。

应用图标由 `brand.py` 生成（16–256 px 多尺寸，小尺寸单独简化），界面左上角的品牌标用同一份绘制逻辑：

```powershell
.\.venv\Scripts\python.exe brand.py teamsub.ico
```

</details>

<details>
<summary><strong>快捷键、托盘与测试</strong></summary>

- **快捷键**：`Ctrl+1` 实时会议、`Ctrl+2` 历史会议、`Ctrl+,` 设置、`F1` 帮助、`Esc` 返回。
- **托盘**：关闭主窗口收进托盘并继续采集与翻译；最小化保留任务栏入口；「退出 TeamSub」才结束程序。托盘不可用时关闭键退回最小化到任务栏。
- **高分屏**：进程声明 DPI 感知，按系统缩放比例整体换算界面尺寸；调试可用 `TEAMSUB_UI_SCALE=1.5` 强制指定。
- **测试**：

```powershell
python -m unittest discover -s tests -p 'test_*.py' -v
```

覆盖版本比较、请求隐私、损坏／截断／中断下载、取消重试、安装预检、会议保存屏障、启动失败恢复记录写入、页面重建及控件定时器；使用临时数据目录，禁用真实字幕采集与外部网络。

</details>

---

当前版本 v0.3.0。自动更新与失败恢复见 [更新说明](docs/UPDATING.md)，客户端兼容性实测范围见 [兼容性说明](docs/COMPATIBILITY.md)。

MIT，见 [LICENSE](LICENSE)。
