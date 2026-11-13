# 上位机打包说明（Windows 单文件）

## 发布命令（推荐）

```bat
packaging\build_release.bat
```

统一入口会：

1. 递增一次 `APP_VERSION`（`ui/__init__.py`）；
2. 构建 Windows 单文件 EXE；
3. 校验文件版本、PCAN 后端并做两次启动冒烟测试；
4. 输出到同一个目录 `dist\windows\`。

产物：

```text
dist\windows\
  JMStudio_<版本>_Windows-x64.exe
```

输出目录只保留 EXE；所有历史版本都保留在同一目录，不再按版本建子目录，也不再生成 DEB、双平台 ZIP。校验和与发布清单写入 `.doc\系统设计\Windows发布_<日期>\`。

## 常用参数

```powershell
# 指定输出目录（仍保持所有版本同目录）
powershell -NoProfile -ExecutionPolicy Bypass -File "packaging\build_release.ps1" `
    -OutputDir "D:\Releases\JMStudio"

# 上次构建失败后按原版本重试，避免再次递增版本
powershell -NoProfile -ExecutionPolicy Bypass -File "packaging\build_release.ps1" `
    -ReleaseVersion "1.4.6"
```

## 只构建、不发布

```bat
packaging\build_exe.bat -OneFile
```

`build_exe.bat` 同样默认递增版本并输出到 `dist\windows\`，但不做冒烟测试和发布清单。日常调试可用：

```bat
packaging\build_exe.bat -OneFile -SkipInstall
```

## 打包功能选择（build_config.json）

`packaging\build_config.json` 决定哪些功能进入 EXE；未列出或为 `false` 的功能在发布版中禁用。新增功能键后必须显式加入该文件，否则发布版默认关闭。

单独校验配置：

```bat
python packaging\prepare_build.py --check
```

## 环境要求

- Windows x64；
- 已安装 PEAK PCAN 驱动，`C:\Windows\System32\PCANBasic.dll` 存在；
- 构建虚拟环境为 `build\windows-release-env`，由 `build_release.ps1` 自动创建/更新。

## 排查

- 构建失败：查看 `.doc\系统设计\Windows发布_<日期>\Windows_<版本>.log`；
- 功能缺失：检查构建日志的 `Features` 行和 `build\staging\resources\feature_flags.json`；
- 冒烟失败：查看同目录下的 `Windows_<版本>.png` 与 `.release.json` 中的 `windows_verification`。
