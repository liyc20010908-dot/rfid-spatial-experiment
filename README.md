# RFID 空间点阵实验

比较不同测试平面、标签角度和天线配置下的 RSSI 与温度读取稳定性，记录喷洒后的温度变化和小车通过时的读取表现。实验结果可导出为交互式 HTML 报告。

## 启动

需要带 Tk 的 Python 3.10 或更新版本。

- 在 macOS 终端进入程序目录。未连接 RFID 读写器时，运行 `bash 2-Demo-Spatial-Test.command`。
- 连接读写器后，运行 `bash 1-Start-Spatial-Test.command`，在程序中选择串口。首次启动会安装 pyserial。
- 演示模式的「6 动态速度验证」可连接模拟车端。真实设备模式使用人工调速和计时。

## 操作说明

- [中文](README_CN.md) / [English](README_EN.md) / [日本語](README_JA.md)
- [模拟车端验证方案](VEHICLE_TEST_PLAN.md)

运行软件测试可执行 `python3 -m unittest -q`。
