# installer/languages

安装向导的简体中文语言文件随仓库自带，不依赖构建机上的 Inno Setup 自带哪些语言。

| 文件 | 来源 |
|---|---|
| `ChineseSimplified.isl` | Inno Setup 官方源码仓库 `jrsoftware/issrc`，标签 `is-7_1_1`，路径 `Files/Languages/ChineseSimplified.isl`（官方简体中文翻译，文件头注明适用于 Inno Setup 6.5.0 及以上） |
| `LICENSE-InnoSetup.txt` | 同一标签下的 `license.txt`，Inno Setup 许可证原文 |

- **原样存放，不做修改。** `ChineseSimplified.isl` 的 SHA-256 是
  `e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d`，
  `tests/test_build_tools.py` 会核对；仓库根目录的 `.gitattributes` 对本目录关闭换行转换，
  保证任何平台检出的都是同一串字节。
- 为什么需要自带：CI 通过 Chocolatey 安装 Inno Setup 6，6.x 各版本的安装包都不带简体中文，
  7.x 起才把它收录为官方语言。6.7.1 的编译器可以直接编译这份文件（文案键与其 `Default.isl` 完全一致）。
- 更新方法：从新标签取回同名文件覆盖本目录里的那一份，同步更新上面的 SHA-256 与本说明。
  如果做了本地修改，必须在文件头注明改了什么（许可证第 4 条）。

`installer/template.iss` 通过 `[Languages]` 引用这里的文件；向导按 Windows 界面语言自动选择
简体中文或英文，两者都不是时才显示语言选择框。
