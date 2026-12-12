# Mocha Debian 镜像与安装器

当前为**未完成实机验收的候选方案**，不要作为正式发行包。系统面向已验证的 16 GB Xiaomi Mocha：APP 为 3 GiB，保留桌面、驱动及 GOP30 动态壁纸，不打包模型和原始高负载壁纸。

首次启动直接进入桌面，不运行首次设置。默认用户名和密码均为 `mocha`，主机名为 `mocha`；请进入桌面后立即运行 `passwd` 修改弱密码。root 账户保持锁定，SSH 默认关闭。Wi-Fi 和蓝牙在桌面设置中配置。

新版源码构建会把 `/home` 放到 UDA 数据分区（约 11 GiB）。系统先挂载 `/srv/mocha-data`，再将它的 `home` 子目录绑定到 `/home`。桌面配置、下载和用户缓存默认用 UDA；现有壁纸路径不变。此布局由镜像构建器准备，刷写仍会清空旧用户数据。

r8 候选镜像中，内置左右扬声器默认 0 dB（ALSA 255），保留功放保护。双摄提供标准 V4L2 预览，镜像不预装相机应用；支持 320×180、640×360、1280×720 和 5、10、15、30 fps 档位。驱动已在实机 RAM 环境验证，整包首次开机和扬声器响度仍待验收。

## Windows 安装

安装会格式化 APP、UDA 和 cache，**先另行备份所有个人文件**。工具保存和核验的 GPT/LNX 备份不能恢复这些文件。仅支持已验证的 16 GB 设备和受支持的 GPT 布局。

当前安装入口为 `tools/Install-Mocha.cmd`，依赖 Python 3.11+、Windows OpenSSH、Android platform-tools 中的 fastboot，以及适用的 Fastboot 和 RNDIS 驱动。候选包默认被拒绝；不能把开发模式视为正式安装。

1. 备份个人数据，给设备充电，关机后按电源＋音量减进入原厂 Fastboot，再通过 USB 直连电脑。
2. 双击 `tools/Install-Mocha.cmd`，程序将立即开始擦除安装。
3. 工具校验镜像、临时启动 RAM 维护环境、备份 GPT/LNX，配置分区并写入与回读校验。安装期间保持连接。
4. 完成后安装器会请求关机。等平板关机后拔掉 USB，再按电源键开机。默认账户和密码均为 `mocha`，请立即更改密码。

若中途失败，请保持 USB 连接并记录错误；不要重复格式化或刷写。工具保留 RAM 维护会话以供排查。GPT/LNX 备份不能替代个人数据备份。

## RAM USB 与冷启动排查

- Windows 会用 1 MiB 分块上传较大的 RAM 载荷，然后在设备上校验整份载荷的 CRC。若在 `uImage` 上传阶段失败，记录最后一条错误及其中已传输的字节数。
- Fastboot 传输和 CRC 通过后，平板会切换成 USB 网卡。若 SSH 超时，先检查主机是否看到了该网卡。Linux 可用 ip -br link 和 ip route get 172.31.124.2 确认路由走平板网卡；若未自动获得地址，给该 USB 网卡配置 172.31.124.1/24，再用只读探测复测。保存最后一条 SSH 错误和 USB 枚举日志，勿分享会话私钥。
- 新版维护镜像识别官方布局中的 640 MiB APP + 640 MiB AP1 变体。刷机前在电脑保存并校验完整 AP1，设备核对原分区与备份哈希后才搬移 AP1，保持其大小及数据。旧预览 ZIP 没有这一处理。其他布局被拒绝时，保留原分区表。
- 对已知原厂双槽布局，如果 APP 的预设路径里没有 Wi-Fi 板级文件，维护镜像会只读检查 AP1。可用 `--probe --probe-wifi --allow-candidate` 验证采集与备份。日志只记录来源分区，板级文件留在本机备份目录。
- 回读通过表示安装文件已写入。若冷启动停在 MOCHA_DIAG_STAGE_7 附近，保留备份和屏幕上首条异常及调用栈。最后一条 regulator 提示无法单独确定出错驱动。

## Windows 单文件安装器

新版 Windows x64 EXE 内置 Fastboot、OpenSSH 客户端与 Ed25519 密钥生成器、依赖 DLL 及原签名的 Xiaomi Fastboot 包。运行 EXE 时允许 UAC，Windows 仍会按本机签名策略验证驱动。RAM USB 网络用 Windows 自带的 RNDIS 驱动。镜像文件按原方式放在 EXE 旁的 image 目录。旧整合包的 EXE 与 _internal 目录应成套使用。

在 Windows x64 上用 Python 和 PyInstaller 构建。输入为已解压的 Android platform-tools、微软的 Win32-OpenSSH x64 包与含原始 INF、CAT 及文件目录的小米驱动包。第三方文件直接打包，保留许可与通知。

    python tools/build-flasher-exe.py --platform-tools C:\platform-tools --openssh C:\deps\OpenSSH-Win64 --usb-drivers C:\deps\xiaomi-usb --output dist

管理员终端中可运行 EXE 并传入 --toolchain-report 加一个 JSON 输出路径，核对内嵌工具版本与密钥生成，无需连接平板。

## eMMC 与硬件适用范围

- 目标固定为小米平板 1 A0101（Tegra K1，Fastboot product=mocha）。[上游板级资料](https://lists.u-boot-project.org/pipermail/u-boot/2024-December/575966.html)记载 16 GB 与 64 GB 原厂规格。
- 安装器按真实 eMMC 扇区和主备 GPT 规划。APP 固定 3 GiB，UDA 使用其余可用空间，兼容正常布局和已知 640 MiB 双槽布局。16/32/64 GB 级几何均有离线测试，32 GB 按换料或改装容量处理。新双槽迁移及较大容量实际冷启动尚待验证。
- 更换 eMMC 不要求复用参考机器的 CID 或芯片型号。仍要求 512 字节扇区、受支持的 GPT、原厂可用引导及目标机自己的 Wi-Fi 板级数据。
- 存储容量不能确定触屏、面板、摄像头、无线芯片或内存改装。当前 r8 设备树覆盖已验收的 Sharp 双 DSI 和 Atmel maXTouch 等硬件；Synaptics 等未确认批次和 3 GB 改装应使用各自的设备树、内核及匹配模块，待实机辨识和验收。小米平板 2 等不同平台不属于本镜像范围。

## 构建与验收

在 Linux root 构建环境使用已经校验的离线 APP/UDA 副本与采集证据，分别运行 `tools/build-distribution-ram.sh` 和 `tools/build-distribution.py`。构建目录、备份与源副本须分开；私有工作目录不得进入发行包。构建器会生成候选状态，不能自动标记 verified。

发布前至少验证全新目标上的完整刷写、3 GiB 分区、首次桌面、默认密码及修改密码、重启、触控、Wi-Fi、蓝牙、声音与壁纸。候选测试可使用 `flash-distribution.py image --probe --allow-candidate` 进行只读 RAM 检查；该检查不会证明刷机或桌面可用。
