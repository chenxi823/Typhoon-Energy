# Typhoon Energy · tc-ocean

自动搜寻热带气旋路径并合成**海表温度（SST）与海洋热含量（OHC）**对比图的 Python 工具包（支持命令行 CLI、批量出图与本地 Web 交互工作台）。

这里是 `build-one` 源码分支，包含应用、网页资源、测试和依赖锁。Windows x64 用户可直接[下载 main 便携版](https://github.com/chenxi823/Typhoon-Energy/archive/refs/heads/main.zip)，解压后双击 `Start.cmd`。

## 核心特性

- **背景海洋场提前取样**：默认按「最大风速 → 最低中心气压 → 首次到达」确定巅峰时刻，自动取**巅峰前 48 小时（2 天）**的日均海洋场，减小台风自身搅动海面造成的冷尾流降温干扰（支持 `--lead-days` 与 `--peak-time` 覆盖）。
- **全球多海盆自动搜寻**：
  - 优先抓取最新公开 **ATCF B-deck**（覆盖 JTWC 西太/印度洋/南半球 `UCAR TCGP` 与 NHC 北大西洋/东太/中太），适合正在活动或近期准实时气旋；
  - 历史气旋与多机构定强自动回退至 **NOAA IBTrACS v04r01**（默认 USA/JTWC/NHC 1 分钟风速 `kt`，可选 `jma` / `cma` / `wmo`），亦支持导入本地 `.dat` / `.csv` 路径文件。
- **双源高精度海洋资料与本地缓存**：
  - **SST**：`NOAA OISST v2.1`（0.25° 逐日，免费免登录，自动兼容近两周 `_preliminary.nc` 命名与 ERDDAP 镜像）；
  - **OHC**：优先调用 `Copernicus Marine GLO12`（1/12° 高精度三维位温 `thetao` 积分，自动路由 `anfc` / `myint` / `my` 覆盖 1993 至今，含精确 $26^\circ\text{C}$ 等温面 $D_{26}$ 子层线性插值）；未配置免费账号或接口受限时，自动降级为免登录的 `NOAA AOML CoastWatch TCHP`（0.25° 逐日，2022 至今）并在图面如实标明数据源。
  - 默认缓存目录为 `./cache/`。修改水印、标注或排版可复用有效缓存，视域超出切片范围或数据过期时会重新下载。用 `--no-cache` 强制刷新。
- **高保真出图排版**：
  - 默认输出 **1 张高清上下并置（2×1）合成图**（上方海温 SST、下方海洋热含量 OHC，经度轴像素级上下对齐），支持 `--layout separate`（独立双图）、`--layout side-by-side`（左右 1×2）或 `--layout all`；
  - 默认全英文专业气象标注，支持 `--lang zh` 切换中文标注、自定义 `--watermark` 与 `--reanalysis` 再分析定强行。

---

## 安装与环境

本项目使用 [`uv`](https://docs.astral.sh/uv/) 管理独立 Python 3.12 虚拟环境：

```powershell
uv sync --extra dev --python 3.12
```

### 配置 Copernicus Marine 免费账号（可选，推荐）

配置后即可解锁与参考图一致的 **1/12°（~9 km）GLO12** 高分辨率中尺度暖涡 OHC 细节（在 [Copernicus Marine](https://data.marine.copernicus.eu/register) 免费注册）：

```powershell
uv run tc-ocean setup-cmems
```

或者将 `.env.example` 复制为 `.env` 并填写：

```dotenv
COPERNICUSMARINE_SERVICE_USERNAME=your_username
COPERNICUSMARINE_SERVICE_PASSWORD=your_password
```

> 若暂不配置账号，程序仍可直接运行并自动降级使用免登录的 `NOAA AOML TCHP`（2022 年至今）。

系统环境变量优先于工作目录的 `.env`。可通过 `TC_OCEAN_CACHE_DIR` 和 `TC_OCEAN_OUTPUT_DIR` 指定缓存及输出目录，相对路径以项目工作目录为准。工作台在每次读取凭证时重新加载 `.env`，密码按字面值读取。

工作台保存的账号和密码以明文写入本机 `.env`。分享项目时请排除该文件、缓存和输出目录，并检查图片上的水印和标注。

---

## 快速使用

### 1. 启动本地 Web 交互工作台（推荐）

```powershell
uv run tc-ocean ui
```

启动后自动在浏览器打开 `http://127.0.0.1:8765`，支持：
- 搜索全球气旋候选列表或指定本地 B-deck / CSV；
- 可视化调整排版方式、提前天数、OHC 数据源、自定义视域（W/E/S/N）、图例角落、水印、附加再分析定强行与中英文；
- 实时 SSE 进度条、巅峰点 SST/OHC 读数汇总卡片、高清大图灯箱预览与一键打开输出目录。

工作台可读取本地文件、修改凭证，建议仅在本机使用。填写本地路径后，可单独填写本地气旋名称。重新搜索会切回在线路径。

同一个工作台按提交顺序逐一出图，同时最多接收 8 个未完成任务。进度连接中断时，页面自动轮询原任务。Web 输出名包含任务编号，重绘时保留已有文件。工作台只保留近期任务状态，磁盘上的 PNG 需要自行清理。

### 2. 命令行 CLI

```powershell
# 搜索匹配气旋
uv run tc-ocean search YAGI --year 2024

# 默认输出上下并置 (2x1) 高清合成图（提前巅峰 48 小时取值）
uv run tc-ocean plot YAGI 2024 --yes

# 完整自定义示例（附加再分析风速、自定义水印、指定经纬范围与独立双图）
uv run tc-ocean plot CHAMPI 2026 `
  --reanalysis "170kt (Unofficial Reanalysis)" `
  --watermark "@your_handle" `
  --extent 120 168 5 36 `
  --layout separate

# 切换中文专业标注，或同时导出合成图 + 独立双图
uv run tc-ocean plot KRATHON 2024 --lang zh --layout all --yes

# 直接使用本地 ATCF B-deck 或 CSV 文件
uv run tc-ocean plot CHAMPI --track-file .\bwp232026.dat --reanalysis "170kt (Unofficial Reanalysis)"
```

#### 数据选择与标注

- 选择 `--agency jma`、`cma` 或 `wmo` 时，按 IBTrACS 中对应机构的整场记录定强。个别时次缺测时保留缺测。仅当整场均无所选机构风速且 WMO 有风速时，整场改用 WMO 风速与气压，并在来源中注明。无可用风速时显示 `N/A`。
- 跨海盆的 IBTrACS 记录可以按任一经过的海盆检索。列表和详情显示首个观测点的海盆。
- 本地 CSV 至少提供 `time,lat,lon`，可添加 `vmax_kt,mslp_hpa`。支持 ISO 8601 及 `YYYYMMDD`、`YYYYMMDDHH`、`YYYYMMDDHHMM`、`YYYYMMDDHHMMSS`。未注明时区时按 UTC 解析。
- `--peak-time` 需落在路径时间范围内，两次观测之间按时间线性插值。没有风速时优先取最低气压时刻，风速与气压均缺失时默认取路径中点，建议显式指定时刻。
- `--extent` 的顺序为西界、东界、南界、北界。跨日期变更线可用 `--extent 150 -140 -30 10`，跨零度经线可用 `--extent 350 15 -20 20`。东西界不能重合。
- `--layout all` 生成上下合成图和两张独立图，共三张。左右合成图使用 `--layout side-by-side`。

### 3. 批量出图

准备 CSV 文件（例如 `storms.csv`），每行提供 `storm` 或 `track_file`。同名气旋需要输出多个版本时，建议为每行设置不同的 `prefix`，以免覆盖同名文件。

```csv
storm,year,basin,agency,watermark,layout,lang,prefix
YAGI,2024,WP,usa,@my_lab,vertical,en,YAGI_2024_USA
YAGI,2024,WP,jma,,vertical,zh,YAGI_2024_JMA
MILTON,2024,NA,usa,,vertical,en,
```

运行批量渲染：

```powershell
uv run tc-ocean batch storms.csv
```

还可指定 `reanalysis`、`lead_days`、`ohc_source`、`extent`。视域列可写成 `120 168 5 36`。单条数据校验或渲染失败会显示记录序号并继续后续任务。全部成功时退出码为 `0`，存在失败时为 `1`。

---

## 测试

测试使用合成网格、临时文件和模拟下载，可离线执行，无需配置 Copernicus 账号。

```powershell
uv run pytest -v
```

## 构建 Windows x64 便携版

在 Windows x64 上安装 uv 后，从项目根目录运行以下命令。构建脚本会独立获取 Python 3.12.13、校验锁文件中的依赖哈希，构建包含网页资源的 wheel，并将可分发文件写入一个新目录。

```powershell
uv run --no-project --python 3.12 tools/windows/build.py dist/windows
```

在输出目录内运行 `Start.cmd --help` 测试命令行，或双击 `Start.cmd` 启动工作台。重新构建时请指定新的空目录。
