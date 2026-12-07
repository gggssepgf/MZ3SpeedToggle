# MZ3SpeedToggle

九号 **MZ3 30** 仪表「真实车速显示」实时开关工具，包含：

- **`lsposed-module/`**：面向九号出行（`cn.ninebot.ninebot`）的 LSPosed 模块，在「九号实验室」页面中以原生 `SettingItem2` 样式注入「真实车速显示」开关，实时读写车辆 `DIS[0xFE]` 寄存器（掉电保存，蓝牙未连接时自动置灰并触发原生未连接提示，兼容加固版与非加固版九号出行）。
- **`firmware/`**：
  - `patch_mz3_dis.py`：面向特定版本 MZ3 30 原厂 DIS 固件的可复现补丁脚本（TEA 解密 → 注入 `DIS[0xFE]` 开关逻辑 → 重算 CRC32 与 TEA 加密）。
  - `MZ3_30_speed_toggle.bin`：基于上述脚本生成的可控速度显示 DIS 固件（418,160 B，SHA-256：`2525ee29e400560ed312f5c793b0e392b3385cfd13959441069f72be44a22919`；默认关闭，保持原厂 25 km/h 表显限制，开启后实时解锁实际车速显示且掉电保存）。

## 固件补丁适用范围

> **注意**：`firmware/patch_mz3_dis.py` 依赖固定 Flash / RAM 地址偏移，**不适用于其他车型或其他版本固件**；脚本运行前会强制校验输入原厂固件的 SHA-256，不匹配将直接中止，避免误打补丁。

- **适用车型**：九号 MZ3 30（`4LDA` / `4LDB`）
- **适用原厂 DIS 固件版本**：`v2.37.8412`（固件标识 `RAW 95PROVC1`，即 `MZ3_30_original.bin`，418,104 B）
- **原厂固件 SHA-256**：`05ce8df3d7e987291254e627da1e5dcac31f27fdbb03bb125ce5d23c099cd1ac`

## 使用前提

> **注意**：必须先为 MZ3 30 刷入配套的 **可控速度显示固件**（`firmware/MZ3_30_speed_toggle.bin`），开关才会生效；在其他固件上操作 `DIS[0xFE]` 可能导致未知后果。

1. 通过 [NinebotDebug](https://github.com/EVWD1337/NinebotDebug) 刷入 `MZ3_30_speed_toggle.bin`。
2. 在手机上安装 Releases 中发布的 `MZ3SpeedToggle-v1.0.0-release.apk`。
3. 在 LSPosed 管理器中启用「MZ3 真实车速开关」，作用域勾选 **九号出行（`cn.ninebot.ninebot`）** 并重启九号出行。
4. 进入九号出行 → **九号实验室**，连接车辆蓝牙后即可通过「真实车速显示」开关实时切换。

## 本地编译 Release

```bash
cd lsposed-module
export KEYSTORE_FILE=/path/to/release.jks
export KEYSTORE_PASSWORD=...
export KEY_ALIAS=mz3speedtoggle
export KEY_PASSWORD=...
./gradlew assembleRelease --no-daemon
```

## 相关项目

- [NinebotDebug](https://github.com/EVWD1337/NinebotDebug)：面向九号电动仪表调试与 DIS/TFT 固件刷写的 Android BLE 工具。
