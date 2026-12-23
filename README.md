# Typhoon Energy · tc-ocean Studio

把热带气旋路径叠加在海表温度（SST）和海洋热含量（OHC）上，查看气旋达到巅峰前的海洋环境。可搜索气旋、导入本地路径，导出带中英文标注的高清 PNG。

**[下载 Windows x64 便携版 ZIP](https://github.com/chenxi823/Typhoon-Energy/archive/refs/heads/main.zip)** · [查看源码和完整使用说明](https://github.com/chenxi823/Typhoon-Energy/tree/build-one) · [下载源码 ZIP](https://github.com/chenxi823/Typhoon-Energy/archive/refs/heads/build-one.zip)

## 开始使用

1. 在 Windows 10（1803 或更新版本）或 Windows 11 的 64 位电脑上，将 ZIP **完整解压**到可写的短路径，例如 `D:\Typhoon`。建议预留 1 GB 以上空间。
2. 双击 **`Start.cmd`**，保持命令窗口打开。首次启动会校验并展开随附的 Python 和依赖，无需安装 Python、uv 或使用管理员权限。若浏览器未自动打开，请访问 [本地工作台](http://127.0.0.1:8765/)。
3. 试着搜索 `YAGI`，年份选 `2024`，选中路径后生成图片。默认对比巅峰前 48 小时的 SST 和 OHC，图片保存在 `output`。

关闭时在命令窗口按 **Ctrl+C**。若提示端口已占用，可在解压目录的 PowerShell 中运行 `.\Start.cmd ui --port 8766`。

## 数据与隐私

- 工作台可以离线启动。首次检索路径、获取海洋数据及地图底图需要联网。下载的资料缓存在 `cache`。
- 无需账号即可尝试 NOAA 的公开数据。免登录的 AOML TCHP 数据从 2022 年起提供，具体日期以数据源可用性为准。需要更早的 OHC 数据或高分辨率 GLO12 时，可在工作台配置 [Copernicus Marine 账号](https://data.marine.copernicus.eu/register)。
- 默认服务仅监听本机。工作台能读取本地文件，保存的账号和密码会以明文写入解压目录下的 `.env`。请勿公开该文件或将运行后的整个目录转发给他人。分享图片前请检查水印及标注。

## 命令行

在解压目录打开 PowerShell，直接使用 `.\Start.cmd` 调用命令行工具。

```powershell
.\Start.cmd --help
.\Start.cmd search YAGI --year 2024
.\Start.cmd plot YAGI 2024 --lang zh --yes
```

## 版本与依赖

`main` 提供 Windows x64 便携版。应用以 Python wheel 分发，`packages` 中还包含 CPython 3.12.13 和按用途分组的依赖压缩包，首次运行通过 Windows PowerShell 和系统自带的 tar 展开。请保留 `packages` 和 `SHA256SUMS`。若展开不完整，关闭工作台后可删除 `.runtime`，再双击启动。

Python 来自 [python-build-standalone](https://github.com/astral-sh/python-build-standalone)，许可文件位于 `packages/python.zip` 内的 `LICENSE.txt`。各第三方依赖的许可和声明随包保留在相应的归档内。其他系统可按 [build-one 的说明](https://github.com/chenxi823/Typhoon-Energy/tree/build-one#安装与环境) 运行源码。
