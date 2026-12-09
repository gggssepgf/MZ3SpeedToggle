# MZ3SpeedToggle

九号 **MZ3 30** 仪表「真实车速显示」实时开关工具套件，支持 **手机端（九号出行 LSPosed 模块 / NinebotDebug）** 与 **车机屏幕端（「设置」菜单第 3 项「彩蛋功能」）** 双向实时切换，状态写入 `DIS[0xFE]` 掉电保存。

## 仓库组成

- **`lsposed-module/`**：面向九号出行（`cn.ninebot.ninebot`）的 LSPosed 模块，在「九号实验室」页面中以原生 `SettingItem2` 样式注入「真实车速显示」开关，实时读写车辆 `DIS[0xFE]` 寄存器（蓝牙未连接时自动置灰并触发原生未连接提示，兼容加固版与非加固版九号出行）。
- **`firmware/`**：
  - `MZ3_30_original.bin`：MZ3 30 原厂 **DIS** 固件（`v2.37.8412`，`418,104 B`，SHA-256：`05ce8df3d7e987291254e627da1e5dcac31f27fdbb03bb125ce5d23c099cd1ac`，可用于恢复原厂或复现补丁）。
  - `patch_mz3_dis.py`：面向 MZ3 30 原厂 DIS 固件的可复现补丁脚本（TEA 解密 → 注入 `DIS[0xFE]` 开关逻辑 → 重算 CRC32 与 TEA 加密）。
  - `MZ3_30_speed_toggle.bin`：可控速度显示 **DIS** 固件（`418,160 B`，SHA-256：`2525ee29e400560ed312f5c793b0e392b3385cfd13959441069f72be44a22919`；默认关闭，保持原厂 25 km/h 表显限制，开启后实时解锁实际车速显示并掉电保存）。
  - `MZ3_30_TFT_v607_stock.bin`：MZ3 30 原厂 **TFT** 固件（`v607` / `v2.5.15`，`4,019,008 B`，MD5：`e146b6c6096ed86ad1c2d69d6eef7f83`，SHA-256：`3b5a729d2f7977b278bd0588fa9f93934cd593255ccc00df68ff369f127c4034`，可用于恢复原厂或复现补丁）。
  - `patch_mz3_tft.py`：面向 MZ3 30 原厂 TFT v607（`v2.5.15`）固件的可复现补丁脚本（TEA 解密 → 修改 A7 LVGL 设置菜单与 AP 串口双向同步逻辑 → 重新打包 3 分区安全包并 TEA 加密）。
  - `MZ3_30_TFT_v607_egg.bin`：带车机菜单开关的 **TFT** 彩蛋功能固件（`3,891,272 B`，MD5：`331f31d862c2a71770dd92af8b5caa4c`，SHA-256：`7f2810f16761186f21523a213d3c5a3bdf3430c1408f0dd57ff5a4ada0223d93`）。在仪表「设置」第 3 项新增「彩蛋功能」开关，**实际功能为实时切换是否解除 25 km/h 表显限速、显示车辆真实车速**（`ON` 写入 `DIS[0xFE] = 0x5A01` 显示真实车速，`OFF` 写入 `0x5A00` 恢复原厂 25 km/h 表显，掉电保存并与手机端双向同步；车机端说明文案刻意低调显示为「开启后可以解锁某些彩蛋功能」）。采用 3 分区安全更新，不修改 Recovery 分区 `nuttx_ota.bin`。

## 固件补丁适用范围

> **注意**：`patch_mz3_dis.py` 与 `patch_mz3_tft.py` 均依赖固定 Flash / RAM 地址偏移，**不适用于其他车型或其他版本固件**；两个脚本运行前都会强制校验输入原厂固件的哈希值，不匹配将直接中止，避免误打补丁。

### DIS 固件补丁（`firmware/patch_mz3_dis.py`）

- **适用车型**：九号 MZ3 30（`4LDA` / `4LDB`）
- **适用原厂 DIS 固件版本**：`v2.37.8412`（固件标识 `RAW 95PROVC1`，即 `MZ3_30_original.bin`，`418,104 B`）
- **原厂 DIS SHA-256**：`05ce8df3d7e987291254e627da1e5dcac31f27fdbb03bb125ce5d23c099cd1ac`

### TFT 固件补丁（`firmware/patch_mz3_tft.py`）

- **适用车型**：九号 MZ3 30（`4LDA` / `4LDB`）
- **适用原厂 TFT 固件版本**：`v607`（车机显示版本 `v2.5.15`，`D2X5` 容器，`4,019,008 B`）
- **原厂 TFT MD5**：`e146b6c6096ed86ad1c2d69d6eef7f83`
- **原厂 TFT SHA-256**：`3b5a729d2f7977b278bd0588fa9f93934cd593255ccc00df68ff369f127c4034`
- **打包说明**：生成的 `MZ3_30_TFT_v607_egg.bin` 包含配套的 `nuttx_ap.bin`、`nuttx_a7.bin` 与 `nuttx_a7_psram_xip.bin` 三个分区（不触碰 `nuttx_ota.bin` Recovery 分区），支持从旧版 TFT 直接升级。

## 使用方法

> **注意**：必须先为 MZ3 30 刷入配套的 **可控速度显示 DIS 固件**（`firmware/MZ3_30_speed_toggle.bin`），手机端开关与车机「彩蛋功能」开关才会生效；在未适配固件上操作 `DIS[0xFE]` 可能导致未知后果。

### 方式一：车机屏幕直接切换（无需手机）

1. 通过优化版 [NinebotDebug](https://github.com/gggssepgf/NinebotDebug)（已内置全套 MZ3 30 DIS / TFT 固件并支持 Wi-Fi 高速刷写）依次刷入：
   - DIS：`MZ3_30_speed_toggle.bin`（内置选项「DIS · MZ3 30 可控速度显示固件」）
   - TFT：`MZ3_30_TFT_v607_egg.bin`（内置选项「TFT · MZ3 30 彩蛋功能固件 · v607」，推荐使用 Wi-Fi 高速写入）
2. 车机重启后进入仪表 **设置 → 彩蛋功能（第 3 项）**，拨轮切换 `ON`（解除 25 km/h 表显限速、显示真实车速）或 `OFF`（恢复原厂 25 km/h 表显），状态实时生效并掉电保存（车机屏幕提示文字低调显示为「开启后可以解锁某些彩蛋功能」）。

### 方式二：九号出行 App「九号实验室」切换（LSPosed）

1. 先刷入 `firmware/MZ3_30_speed_toggle.bin`。
2. 安装 Releases 中发布的 `MZ3SpeedToggle-v1.0.0-release.apk`。
3. 在 LSPosed 管理器中启用「MZ3 真实车速开关」，作用域勾选 **九号出行（`cn.ninebot.ninebot`）** 并重启九号出行。
4. 进入九号出行 → **九号实验室**，连接车辆蓝牙后即可通过「真实车速显示」开关实时切换（与车机「彩蛋功能」及 NinebotDebug 开关状态双向同步）。

## 复现 DIS / TFT 补丁

仓库已包含对应的原厂底包，直接运行即可原地重新生成补丁固件：

```bash
python firmware/patch_mz3_dis.py
python firmware/patch_mz3_tft.py
```

## 本地编译 Release（LSPosed 模块）

```bash
cd lsposed-module
export KEYSTORE_FILE=/path/to/release.jks
export KEYSTORE_PASSWORD=...
export KEY_ALIAS=mz3speedtoggle
export KEY_PASSWORD=...
./gradlew assembleRelease --no-daemon
```

## 相关项目

- [NinebotDebug（优化版，内置 MZ3 30 DIS/TFT 固件与 Wi-Fi 高速刷写）](https://github.com/gggssepgf/NinebotDebug)
- [NinebotDebug（原版上游仓库）](https://github.com/EVWD1337/NinebotDebug)
