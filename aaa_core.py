import queue
import threading
import time
from dataclasses import dataclass
import serial

# ========================= 用户配置 (User Configuration) =========================

# RFID读写器与Arduino串口配置
RFID_COM = "COM3"
RFID_BAUDRATE = 115200

ARDUINO_COM = "COM4"
ARDUINO_BAUDRATE = 9600
ARDUINO_BOOT_WAIT = 2.0  # 等待Arduino重启并初始化的时间

# 只使用这枚标签的温度控制继电器
TARGET_EPC = "E282403D000218DB0476532B"

# 喷水后温度下降达到此值，自动关闭继电器（已按照需求从 2.0 修改为 0.5）
TARGET_DROP_C = 0.5

# 原厂配置文件启用的是Ant1 (天线1)
ANTENNA_INDEX = 1
TX_POWER_DBM = 24  # 发射功率设置为24 dBm

# 如果读取器型号是UTR-L202AS-4CH，请改为True以适应特定频率参数
IS_UTR_L202AS_4CH = False

# 通信超时与测量间隔
RESPONSE_TIMEOUT = 1.0
MEASUREMENT_INTERVAL = 0.5

# 输入"1"手动开启喷水时，最后一次读到的有效温度的时效性不能超过5秒
TARGET_TEMPERATURE_MAX_AGE_SECONDS = 5.0

# 当持续出现未读到标签（空轮）时的重试策略
REAPPLY_SENSOR_SELECT_AFTER_EMPTY_CYCLES = 5  # 5个空轮后重写Sensor Select
REINITIALIZE_AFTER_EMPTY_CYCLES = 20          # 20个空轮后完整初始化读写器

# 校准数据缓存参数
CALIBRATION_STARTUP_ATTEMPTS = 3               # 启动时获取校准数据的尝试次数
CALIBRATION_REFRESH_MIN_INTERVAL_SECONDS = 5.0 # 两次刷新校准缓存的最小时间间隔

# 喷水时间不设上限
# 但控制标签连续丢失5秒时，为了安全起见仍自动关闭继电器
CONTROL_TAG_LOSS_TIMEOUT_SECONDS = 5.0

# 拒绝使用明显不合理的温度参与控制（范围过滤）
MIN_VALID_TEMPERATURE_C = -40.0
MAX_VALID_TEMPERATURE_C = 125.0

# 是否显示RFID原始数据帧用于调试
DEBUG_RAW_FRAME = False

# Arduino程序通信指令（以板上固件 sketch_nov9a 的实际代码为准）：
# 固件收到 '2' → 引脚拉低 → 低电平触发继电器吸合 → 开泵
# 固件收到 '1' → 引脚置高 → 继电器释放 → 关泵
# 注意：固件文件头的注释把 1/2 写反了，以 loop() 里的代码为准
RELAY_ON_COMMAND = b"2"
RELAY_OFF_COMMAND = b"1"

# ==========================================================

# 通信协议特定的控制字符
STX = 0x02
ETX = 0x03
CR = 0x0D

# 常用命令响应码
CMD_ACK = 0x30
CMD_NACK = 0x31
CMD_UHF = 0x55
CMD_TAG_RESPONSE = 0x6C

# 设置与读取相关的详细指令类型
DETAIL_SET_SELECT = 0x30
DETAIL_SET_INVENTORY = 0x31
DETAIL_SET_EXPAND_SELECT = 0x32
DETAIL_SET_PARAMETER = 0x33
DETAIL_INVENTORY_READ = 0x14
DETAIL_INVENTORY_READ_RESPONSE = 0x0A

PARAM_COMMAND = 0x00

# 存储区定义
MEMBANK_RESERVED = 0x00
MEMBANK_EPC = 0x01
MEMBANK_TID = 0x02
MEMBANK_USER = 0x03

TARGET_INVENTORIED_S0 = 0x00

# Select命令的动作参数
ACTION_000 = 0x00
ACTION_010 = 0x02

# 用于匹配温感标签的TID和User区掩码
TEMP_TAG_TID_MASK = bytes.fromhex("E2824003")
TEMP_TAG_TID_MASK_BITS = 28
TEMP_SENSOR_USER_MASK = bytes.fromhex("20")


@dataclass
class Calibration:
    """保存从标签内部读取出的原厂温度校准参数"""
    code1: int
    temp1: int
    code2: int
    temp2: int


@dataclass
class SensorReading:
    """保存从标签读取到的芯片原始温度码和信号强度"""
    sensor_code: int
    on_chip_rssi: int
    temp_code: int


@dataclass
class TagReadResult:
    """一次InventoryRead事务的分层诊断结果，用于监控盘点健康度。"""
    data: dict
    tag_response_count: int
    parsed_count: int
    parse_error_count: int
    checksum_error_count: int
    ack_received: bool
    nack_received: bool


def build_utr_command(command_kind, payload=b"", reader_id=0):
    """
    按照官方SDK ConstructCmd()生成TAKAYA命令的二进制字节流。
    帧结构：[STX] [ReaderID] [Command] [Length] [Payload] [ETX] [Checksum] [CR]
    """
    frame = bytearray([
        STX,
        reader_id,
        command_kind,
        len(payload)
    ])
    frame.extend(payload)
    frame.append(ETX)
    frame.append(sum(frame) & 0xFF)  # 计算Checksum
    frame.append(CR)
    return bytes(frame)


def build_inventory_read_command(memory_bank, start_word, word_count):
    """构建读取标签指定存储区数据的指令"""
    payload = bytes([
        DETAIL_INVENTORY_READ,
        memory_bank,
        (start_word >> 24) & 0xFF,
        (start_word >> 16) & 0xFF,
        (start_word >> 8) & 0xFF,
        start_word & 0xFF,
        word_count
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_command_scan_mode():
    """构建将读写器设置为命令扫描模式的指令"""
    payload = bytes([
        0x00, 0x00, 0x00, 0xD0, 0x00, 0x00, 0x00
    ])
    return build_utr_command(0x4E, payload)


def build_set_inventory_command(use_select=True):
    """构建设置盘点参数的指令，开启Pilot Tone并根据需要启用Select逻辑"""
    option1 = 0
    if use_select:
        option1 |= 0x01
    option1 |= 0x02
    option1 |= 0x04
    option1 |= 3 << 3

    # 0xD0表示使用Pilot Tone
    payload = bytes([
        DETAIL_SET_INVENTORY,
        PARAM_COMMAND,
        option1,
        0xD0,
        0x81,
        MEMBANK_TID,
        0x00, 0x00, 0x00, 0x00, 0x02
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_antenna_command(antenna_index):
    """构建设置活动天线的指令"""
    if antenna_index not in (0, 1, 2, 3):
        raise ValueError("Antenna index must be 0, 1, 2, or 3")
    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x00,
        PARAM_COMMAND,
        0x80,
        1 << antenna_index,
        0x00, 0x00, 0x00
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_power_command(power_dbm):
    """构建设置发射功率以及载波侦听/发射时间的指令"""
    power_tenth_dbm = int(power_dbm * 10)
    tx_on_time = 100
    tx_off_time = 50
    lbt_time = 200

    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x01,
        PARAM_COMMAND,
        power_tenth_dbm & 0xFF,
        (power_tenth_dbm >> 8) & 0xFF,
        tx_on_time & 0xFF,
        (tx_on_time >> 8) & 0xFF,
        tx_off_time & 0xFF,
        (tx_off_time >> 8) & 0xFF,
        lbt_time & 0xFF,
        (lbt_time >> 8) & 0xFF
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_frequency_command(is_l202as=False):
    """构建设置工作频率的指令，区分不同型号读写器"""
    if is_l202as:
        start_channel = 5
        channel_byte1 = 0x00
        channel_byte2 = 0x00
        channel_byte3 = 0x00
    else:
        start_channel = 26
        channel_byte1 = 0xC0
        channel_byte2 = 0x1F
        channel_byte3 = 0x00

    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x02,
        PARAM_COMMAND,
        start_channel,
        0x00,
        channel_byte1, channel_byte2, channel_byte3,
        0x00, 0x00, 0x00, 0x00
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_rf_tag_communication_command():
    """构建设置RF标签通信参数的指令（重试次数等）"""
    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x04,
        PARAM_COMMAND,
        0x18,
        (-65) & 0xFF,
        0x12  # Inventory重试2次, Read/Write重试1次
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_epc_parameter_command():
    """构建设置EPC参数的指令"""
    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x05,
        PARAM_COMMAND,
        0x08
    ])
    return build_utr_command(CMD_UHF, payload)


def build_set_access_password_command():
    """构建设置访问密码为0的指令"""
    payload = bytes([
        DETAIL_SET_PARAMETER,
        0x03,
        0x00, 0x00, 0x00, 0x00, 0x00
    ])
    return build_utr_command(CMD_UHF, payload)


def pack_select_header(memory_bank, action, target):
    """打包Select命令的头部配置位"""
    return memory_bank | ((action & 0x07) << 2) | ((target & 0x07) << 5)


def build_set_select_command(
    memory_bank, start_bit_address, mask_length_bits, mask_value, action, target=TARGET_INVENTORIED_S0
):
    """构建基础的Select指令，用于匹配特定的标签特征位"""
    mask_byte_count = (mask_length_bits + 7) // 8
    mask = bytes(mask_value[:mask_byte_count])

    if len(mask) < mask_byte_count:
        mask += bytes(mask_byte_count - len(mask))

    payload = bytearray([
        DETAIL_SET_SELECT,
        PARAM_COMMAND,
        pack_select_header(memory_bank, action, target),
        0x00,
        (start_bit_address >> 24) & 0xFF,
        (start_bit_address >> 16) & 0xFF,
        (start_bit_address >> 8) & 0xFF,
        start_bit_address & 0xFF,
        mask_length_bits
    ])
    payload.extend(mask)
    return build_utr_command(CMD_UHF, payload)


def build_set_expand_select_command(select_items):
    """构建扩展Select指令，允许组合多个匹配条件"""
    if not 1 <= len(select_items) <= 7:
        raise ValueError("Expand Select items count must be between 1 and 7")

    payload = bytearray([
        DETAIL_SET_EXPAND_SELECT,
        PARAM_COMMAND,
        len(select_items)
    ])

    for (memory_bank, start_bit_address, mask_length_bits, mask_value, action, target) in select_items:
        payload.extend([
            pack_select_header(memory_bank, action, target),
            0x00,
            (start_bit_address >> 24) & 0xFF,
            (start_bit_address >> 16) & 0xFF,
            (start_bit_address >> 8) & 0xFF,
            start_bit_address & 0xFF,
            mask_length_bits
        ])

        fixed_mask = bytearray(16)
        source_mask = bytes(mask_value)
        copy_count = min(16, (mask_length_bits + 7) // 8, len(source_mask))
        fixed_mask[:copy_count] = source_mask[:copy_count]
        payload.extend(fixed_mask)

    return build_utr_command(CMD_UHF, payload)


# 全局预定义好的两次Read命令参数
CALIBRATION_READ_CMD = build_inventory_read_command(MEMBANK_USER, 8, 4)
SENSOR_READ_CMD = build_inventory_read_command(MEMBANK_RESERVED, 12, 3)


def extract_frames(buffer):
    """依据Length字段提取TAKAYA完整数据帧"""
    frames = []
    while True:
        try:
            start_index = buffer.index(STX)
        except ValueError:
            buffer.clear()
            break

        if start_index > 0:
            del buffer[:start_index]

        if len(buffer) < 4:
            break

        payload_length = buffer[3]
        total_length = 4 + payload_length + 3

        if total_length < 7 or total_length > 1024:
            del buffer[0]
            continue

        if len(buffer) < total_length:
            break

        candidate = bytes(buffer[:total_length])

        if candidate[-3] == ETX and candidate[-1] == CR:
            frames.append(candidate)
            del buffer[:total_length]
        else:
            del buffer[0]

    return frames


def verify_checksum(frame):
    """校验数据帧的校验和是否合法"""
    return (
        len(frame) >= 7
        and (sum(frame[:-2]) & 0xFF) == frame[-2]
    )


def receive_transaction(rfid, timeout):
    """阻塞等待串口数据并提取一整个事务的帧组合"""
    frames = []
    buffer = bytearray()
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        waiting = rfid.in_waiting
        if waiting:
            buffer.extend(rfid.read(waiting))
            for frame in extract_frames(buffer):
                frames.append(frame)
                if DEBUG_RAW_FRAME:
                    state = "OK" if verify_checksum(frame) else "NG"
                    print(f"    RAW={frame.hex().upper()} Checksum={state}")

                # 收到ACK或者NACK通常代表事务的终点
                if frame[2] in (CMD_ACK, CMD_NACK):
                    return frames
        time.sleep(0.005)

    return frames


def send_command(rfid, command, timeout=RESPONSE_TIMEOUT):
    """发送二进制指令并等待返回结果帧列表"""
    rfid.write(command)
    rfid.flush()
    return receive_transaction(rfid, timeout)


def command_succeeded(frames):
    """基于返回帧判断命令是否成功执行完毕"""
    if any(not verify_checksum(frame) for frame in frames):
        return False
    if any(frame[2] == CMD_NACK for frame in frames):
        return False
    return any(frame[2] == CMD_ACK for frame in frames)


def send_setup_step(rfid, name, command):
    """发送一个配置步骤，并打印进度（已翻译为英文输出）"""
    frames = send_command(rfid, command)
    success = command_succeeded(frames)
    
    print(f"{'✅' if success else '❌'} {name}")

    if not success:
        if frames:
            print("   Response: " + " / ".join(frame.hex().upper() for frame in frames))
        else:
            print("   No response received")
    return success


def initialize_reader(rfid):
    """向读写器发送一整套初始化与参数配置流程"""
    print("\n========== Automatically initializing RFID reader ==========")

    setup_steps = [
        ("Switch to Command Scan mode", build_set_command_scan_mode()),
        ("Set Inventory parameters", build_set_inventory_command(use_select=True)),
        (f"Enable Ant{ANTENNA_INDEX}", build_set_antenna_command(ANTENNA_INDEX)),
        (f"Set TX power to {TX_POWER_DBM} dBm", build_set_power_command(TX_POWER_DBM)),
        ("Set Japanese RFID working frequency", build_set_frequency_command(IS_UTR_L202AS_4CH)),
        ("Set RF tag communication parameters", build_set_rf_tag_communication_command()),
        ("Set EPC response parameters", build_set_epc_parameter_command()),
        ("Set Access Password to 00000000", build_set_access_password_command())
    ]

    for name, command in setup_steps:
        if not send_setup_step(rfid, name, command):
            print("❌ Initialization aborted, please check the failed steps above")
            return False

    print("✅ RFID initialization completed")
    print("=============================================\n")
    return True


def configure_calibration_select(rfid):
    """配置读写器以在盘点时过滤并选择目标标签的校准数据区"""
    primary = build_set_select_command(
        memory_bank=MEMBANK_TID,
        start_bit_address=0,
        mask_length_bits=TEMP_TAG_TID_MASK_BITS,
        mask_value=TEMP_TAG_TID_MASK,
        action=ACTION_000
    )
    expanded = build_set_expand_select_command([
        (MEMBANK_EPC, 32, 0, b"", ACTION_010, TARGET_INVENTORIED_S0),
        (MEMBANK_EPC, 0, 0, b"", ACTION_010, TARGET_INVENTORIED_S0)
    ])
    return (
        command_succeeded(send_command(rfid, primary))
        and command_succeeded(send_command(rfid, expanded))
    )


def configure_sensor_select(rfid):
    """配置读写器以在盘点时专门读取标签动态测温数据区"""
    primary = build_set_select_command(
        memory_bank=MEMBANK_USER,
        start_bit_address=224,
        mask_length_bits=0,
        mask_value=b"",
        action=ACTION_000
    )
    expanded = build_set_expand_select_command([
        (MEMBANK_TID, 0, TEMP_TAG_TID_MASK_BITS, TEMP_TAG_TID_MASK, ACTION_010, TARGET_INVENTORIED_S0),
        (MEMBANK_USER, 208, 8, TEMP_SENSOR_USER_MASK, ACTION_010, TARGET_INVENTORIED_S0)
    ])
    return (
        command_succeeded(send_command(rfid, primary))
        and command_succeeded(send_command(rfid, expanded))
    )


def parse_inventory_read_response(frame):
    """解析标签盘点读取响应，提取EPC及负载数据"""
    if (
        len(frame) < 12
        or frame[0] != STX
        or frame[2] != CMD_TAG_RESPONSE
        or frame[4] != DETAIL_INVENTORY_READ_RESPONSE
        or not verify_checksum(frame)
    ):
        return None

    try:
        n1 = frame[8]
        pc_epc_start = 9
        pc_epc_end = pc_epc_start + n1

        if pc_epc_end >= len(frame) - 3:
            return None

        pc_epc = frame[pc_epc_start:pc_epc_end]
        if len(pc_epc) < 2:
            return None

        epc = bytes(pc_epc[2:])

        n2 = frame[pc_epc_end]
        data_start = pc_epc_end + 1
        data_end = data_start + n2

        if n2 == 0 or data_end > len(frame) - 3:
            return None

        return (epc, bytes(frame[data_start:data_end]))
    except IndexError:
        return None


def read_tag_data(rfid, command):
    """发送给定的读取指令并聚合盘点结果（分类统计错误情况）"""
    results = {}
    tag_response_count = 0
    parsed_count = 0
    parse_error_count = 0
    checksum_error_count = 0
    ack_received = False
    nack_received = False

    frames = send_command(rfid, command)

    for frame in frames:
        if not verify_checksum(frame):
            checksum_error_count += 1
            continue

        if frame[2] == CMD_ACK:
            ack_received = True
            continue

        if frame[2] == CMD_NACK:
            nack_received = True
            continue

        if frame[2] != CMD_TAG_RESPONSE:
            continue

        tag_response_count += 1
        parsed = parse_inventory_read_response(frame)

        if parsed is not None:
            epc, data = parsed
            results[epc.hex().upper()] = data
            parsed_count += 1
        else:
            parse_error_count += 1

    return TagReadResult(
        data=results,
        tag_response_count=tag_response_count,
        parsed_count=parsed_count,
        parse_error_count=parse_error_count,
        checksum_error_count=checksum_error_count,
        ack_received=ack_received,
        nack_received=nack_received
    )


def parse_calibration(data):
    """从标签特定区域数据中提取出用于计算温度的4个校准参数"""
    if len(data) < 8:
        return None

    code1 = (data[2] << 4) | ((data[3] & 0xF0) >> 4)
    temp1 = (((data[3] & 0x0F) << 7) | ((data[4] & 0xFE) >> 1))
    code2 = (((data[4] & 0x01) << 11) | (data[5] << 3) | ((data[6] & 0xE0) >> 5))
    temp2 = (((data[6] & 0x1F) << 6) | ((data[7] & 0xFC) >> 2))

    if code1 * temp1 * code2 * temp2 == 0 or code1 == code2:
        return None

    return Calibration(code1, temp1, code2, temp2)


def parse_sensor(data):
    """解析包含原始温度码和芯片RSSI的实时传感响应数据"""
    if len(data) < 6:
        return None

    reading = SensorReading(
        sensor_code=(((data[0] & 0x01) << 8) | data[1]),
        on_chip_rssi=(data[3] & 0x1F),
        temp_code=(((data[4] & 0x0F) << 8) | data[5])
    )

    if reading.temp_code == 0 or reading.on_chip_rssi == 0:
        return None

    return reading


def calculate_temperature(calibration, sensor):
    """利用标签校准数据将传感器原码转换为实际摄氏度"""
    temperature = 0.1 * (
        (calibration.temp2 - calibration.temp1)
        / (calibration.code2 - calibration.code1)
        * (sensor.temp_code - calibration.code1)
        + calibration.temp1
        - 800
    )
    return round(temperature, 1)


def relay_on(arduino):
    """向Arduino发送字符2，打开低电平触发继电器。"""
    arduino.write(RELAY_ON_COMMAND)
    arduino.flush()
    print("✅ Sent ON command to Arduino: 2")
    print("✅ Relay should be ON, sprinkler started spraying")


def relay_off(arduino):
    """向Arduino发送字符1，关闭低电平触发继电器。"""
    arduino.write(RELAY_OFF_COMMAND)
    arduino.flush()
    print("🛑 Sent OFF command to Arduino: 1")
    print("🛑 Relay should be OFF, sprinkler stopped spraying")


def console_input_worker(command_queue):
    """
    PyCharm控制台兼容输入线程。
    通过子线程监听输入，以免阻塞主程序的温感读取循环。
    """
    while True:
        try:
            text = input().strip().lower()
        except (EOFError, OSError, UnicodeError):
            return

        if text in ("1", "c", "q"):
            command_queue.put(text)
        elif text:
            print("⚠ Invalid command: Please enter 1, c, or q, then press Enter")


def read_console_command(command_queue):
    """非阻塞式尝试从指令队列中获取最新指令"""
    try:
        return command_queue.get_nowait()
    except queue.Empty:
        return None


def empty_read_result():
    """返回一个默认的空盘点结果对象"""
    return TagReadResult(
        data={},
        tag_response_count=0,
        parsed_count=0,
        parse_error_count=0,
        checksum_error_count=0,
        ack_received=False,
        nack_received=False
    )


def acquire_calibrations(rfid, database):
    """发起并收集温感标签校准数据的操作过程"""
    if not configure_calibration_select(rfid):
        print("⚠ Calibration data Select setup failed")
        return empty_read_result(), 0

    read_result = read_tag_data(rfid, CALIBRATION_READ_CMD)
    for epc, data in read_result.data.items():
        calibration = parse_calibration(data)
        if calibration is not None:
            database[epc] = calibration

    return read_result, len(database)


def acquire_temperatures(rfid, calibration_database, configure_select=False):
    """发起实时温度读取，并将原始读取结果利用校准数据库转换为可用摄氏度"""
    if configure_select and not configure_sensor_select(rfid):
        print("⚠ Real-time data Select setup failed")
        return ({}, empty_read_result(), 0, 0)

    read_result = read_tag_data(rfid, SENSOR_READ_CMD)
    temperatures = {}
    sensor_parse_error_count = 0
    missing_calibration_count = 0

    for epc, data in read_result.data.items():
        sensor = parse_sensor(data)
        calibration = calibration_database.get(epc)

        if sensor is None:
            sensor_parse_error_count += 1
            continue

        if calibration is None:
            missing_calibration_count += 1
            continue

        temperature = calculate_temperature(calibration, sensor)

        # 剔除异常温度干扰控制逻辑
        if not (MIN_VALID_TEMPERATURE_C <= temperature <= MAX_VALID_TEMPERATURE_C):
            sensor_parse_error_count += 1
            continue

        temperatures[epc] = (temperature, sensor)

    return (
        temperatures,
        read_result,
        sensor_parse_error_count,
        missing_calibration_count
    )


def main():
    """主程序入口：负责串口初始化，核心控制逻辑循环与异常恢复机制"""
    rfid = None
    arduino = None

    relay_is_on = False
    calibration_database = {}
    empty_cycle_count = 0
    last_calibration_refresh_time = 0.0

    initial_temperature = None
    latest_target_temperature = None
    latest_target_temperature_time = None

    command_queue = queue.Queue()

    # 启动提示信息
    print("================================================")
    print("RFID Temperature Feedback Sprinkler Control (PyCharm Compatible)")
    print(f"RFID Serial Port: {RFID_COM}")
    print(f"Arduino Serial Port: {ARDUINO_COM}")
    print(f"Antenna: Ant{ANTENNA_INDEX}")
    print(f"Power: {TX_POWER_DBM} dBm")
    print(f"Control Tag: {TARGET_EPC}")
    print(f"Auto-off condition: Temperature drops by {TARGET_DROP_C:.1f}°C")
    print("Spraying time: Unlimited (no longer auto-closes after 30s)")
    print("Operation: Enter 1 + Enter = ON; Enter c + Enter = OFF;")
    print("           Enter q + Enter = Quit")
    print("================================================")

    try:
        # 初始化与Arduino的通信
        arduino = serial.Serial(
            port=ARDUINO_COM,
            baudrate=ARDUINO_BAUDRATE,
            timeout=0.2,
            write_timeout=1
        )
        print(f"✅ Connected to Arduino: {ARDUINO_COM}")
        print("Waiting for Arduino to boot...")
        time.sleep(ARDUINO_BOOT_WAIT)
        arduino.reset_input_buffer()
        arduino.reset_output_buffer()

        # 启动时确保继电器关闭状态以防异常
        relay_off(arduino)

        # 初始化与RFID读写器的通信
        rfid = serial.Serial(
            port=RFID_COM,
            baudrate=RFID_BAUDRATE,
            timeout=0.1,
            write_timeout=1
        )
        time.sleep(0.2)
        rfid.reset_input_buffer()
        rfid.reset_output_buffer()
        print(f"✅ Connected to RFID Reader: {RFID_COM}")

        if not initialize_reader(rfid):
            return

        print("Reading and caching tag calibration data...")

        # 启动时优先尝试构建所有标签的校准数据库
        for attempt in range(1, CALIBRATION_STARTUP_ATTEMPTS + 1):
            (calibration_result, calibration_count) = acquire_calibrations(rfid, calibration_database)
            last_calibration_refresh_time = time.monotonic()
            
            print(
                f"Calibration attempt {attempt}/{CALIBRATION_STARTUP_ATTEMPTS} | "
                f"Raw response={calibration_result.tag_response_count} | "
                f"Successfully parsed={calibration_result.parsed_count} | "
                f"Cached={calibration_count}"
            )

            # 一旦找到目标控制标签的数据即可提前结束预热
            if TARGET_EPC in calibration_database:
                break

        if not calibration_database:
            print("⚠ No valid calibration data obtained at startup; program will continue and retry as needed")
        elif TARGET_EPC not in calibration_database:
            print(f"⚠ Calibration data for other tags obtained, but missing data for control tag {TARGET_EPC}")

        if not configure_sensor_select(rfid):
            print("❌ Initial real-time temperature Sensor Select setup failed")
            return

        print(f"Waiting for valid temperature from control tag {TARGET_EPC}...")
        print("After reading a valid temperature, input 1 and press Enter to start spraying.")

        # 启动独立线程以处理用户的控制台输入
        input_thread = threading.Thread(
            target=console_input_worker,
            args=(command_queue,),
            daemon=True
        )
        input_thread.start()

        # 核心主循环
        while True:
            # 读取当前所有传感器的温度
            (
                temperatures,
                sensor_result,
                sensor_parse_error_count,
                missing_calibration_count
            ) = acquire_temperatures(rfid, calibration_database, configure_select=False)

            if temperatures:
                timestamp = time.strftime("%H:%M:%S")
                print(f"\n[{timestamp}] Detected {len(temperatures)} temperature sensor tag(s)")

                for epc, (temperature, sensor) in temperatures.items():
                    marker = " [Control Tag]" if epc == TARGET_EPC else ""
                    print(
                        f"🌡 EPC={epc}{marker} | "
                        f"Temperature={temperature:.1f}°C | "
                        f"TempCode={sensor.temp_code} | "
                        f"OnChipRSSI={sensor.on_chip_rssi}"
                    )

                target_result = temperatures.get(TARGET_EPC)
                
                # 更新目标标签控制逻辑
                if target_result is None:
                    print(f"⚠ Control tag {TARGET_EPC} not read in this cycle, temperature difference not updated")
                else:
                    current_temperature = target_result[0]
                    latest_target_temperature = current_temperature
                    latest_target_temperature_time = time.monotonic()

                    # 如果正在喷水控制，检查是否达到降温要求
                    if relay_is_on and initial_temperature is not None:
                        temperature_drop = initial_temperature - current_temperature
                        print(
                            f"📉 Control Status | "
                            f"Initial={initial_temperature:.1f}°C | "
                            f"Current={current_temperature:.1f}°C | "
                            f"Drop={temperature_drop:.1f}°C | "
                            f"Target={TARGET_DROP_C:.1f}°C"
                        )

                        if temperature_drop >= TARGET_DROP_C:
                            print(f"\n✅ Control tag temperature has dropped by {temperature_drop:.1f}°C, reached auto-off condition")
                            relay_off(arduino)
                            relay_is_on = False
                            initial_temperature = None
                            print("For the next spraying cycle, please input 1 and press Enter again.")
                        else:
                            remaining_drop = TARGET_DROP_C - temperature_drop
                            print(f"💧 Relay remains ON, needs to drop by another {remaining_drop:.1f}°C")

            elif sensor_result.tag_response_count > 0:
                print(
                    f"⚠ Sensor response received but no valid temperature calculated | "
                    f"Raw response={sensor_result.tag_response_count} | "
                    f"Frame parsed={sensor_result.parsed_count} | "
                    f"Data parsing/range error={sensor_parse_error_count} | "
                    f"Missing calibration={missing_calibration_count} | "
                    f"Checksum error={sensor_result.checksum_error_count}"
                )

            # 通信空轮计数逻辑，用于触发自动恢复机制
            if sensor_result.tag_response_count == 0:
                empty_cycle_count += 1
                print(
                    f"⚠ No raw sensor response in this cycle "
                    f"({empty_cycle_count}/{REINITIALIZE_AFTER_EMPTY_CYCLES}), "
                    f"ACK={sensor_result.ack_received}, "
                    f"NACK={sensor_result.nack_received}, "
                    f"Checksum error={sensor_result.checksum_error_count}"
                )
            else:
                empty_cycle_count = 0

            now = time.monotonic()

            # 按需动态刷新缺失标签的校准数据
            if missing_calibration_count > 0 and (now - last_calibration_refresh_time >= CALIBRATION_REFRESH_MIN_INTERVAL_SECONDS):
                print("🔄 Detected tag with missing calibration, refreshing calibration cache as needed...")
                (calibration_result, calibration_count) = acquire_calibrations(rfid, calibration_database)
                last_calibration_refresh_time = now
                
                print(
                    f"Calibration refresh | "
                    f"Raw response={calibration_result.tag_response_count} | "
                    f"Successfully parsed={calibration_result.parsed_count} | "
                    f"Cached={calibration_count}"
                )

                if not configure_sensor_select(rfid):
                    print("⚠ Failed to restore Sensor Select after calibration refresh")

            # 轻度漏读异常恢复
            if empty_cycle_count == REAPPLY_SENSOR_SELECT_AFTER_EMPTY_CYCLES:
                print("\n🔄 Consecutive missed reads, rewriting Sensor Select first")
                if not configure_sensor_select(rfid):
                    print("⚠ Rewriting Sensor Select failed")

            # 重度漏读异常恢复：完整重置设备
            if empty_cycle_count >= REINITIALIZE_AFTER_EMPTY_CYCLES:
                print("\n♻ Sustained missing sensor responses, auto re-initializing reader")

                if relay_is_on:
                    print("⚠ Reader is about to re-initialize, safely turning off sprinkler first")
                    relay_off(arduino)
                    relay_is_on = False
                    initial_temperature = None

                rfid.reset_input_buffer()
                if not initialize_reader(rfid):
                    print("❌ Auto re-initialization failed, retrying in 2 seconds")
                    time.sleep(2)
                elif not configure_sensor_select(rfid):
                    print("⚠ Sensor Select setup failed after re-initialization")
                empty_cycle_count = 0

            now = time.monotonic()

            # 喷水超时断开保护 (依赖传感器通信时间，而非无脑设上限)
            if relay_is_on:
                stop_reason = None
                if (
                    latest_target_temperature_time is None
                    or (now - latest_target_temperature_time >= CONTROL_TAG_LOSS_TIMEOUT_SECONDS)
                ):
                    stop_reason = (
                        f"No valid temperature from control tag for "
                        f"{CONTROL_TAG_LOSS_TIMEOUT_SECONDS:.1f} consecutive seconds"
                    )

                if stop_reason is not None:
                    print(f"\n🛡 Safe shutdown: {stop_reason}")
                    relay_off(arduino)
                    relay_is_on = False
                    initial_temperature = None

            # 处理用户输入命令
            console_command = read_console_command(command_queue)
            if console_command is not None:
                print(f"\n⌨ Control command received: {console_command}")

            if console_command == "q":
                print("User inputted q, exiting program")
                break

            if console_command == "c":
                if relay_is_on:
                    relay_off(arduino)
                    relay_is_on = False
                    initial_temperature = None
                    print("Manually stopped this spraying cycle; input 1 and press Enter to restart.")
                else:
                    print("Relay is already in OFF state")

            if console_command == "1":
                if relay_is_on:
                    print("⚠ Relay is already ON, no need to repeat the operation")
                elif (
                    latest_target_temperature is None
                    or latest_target_temperature_time is None
                    or (time.monotonic() - latest_target_temperature_time > TARGET_TEMPERATURE_MAX_AGE_SECONDS)
                ):
                    print(f"⚠ Latest valid temperature for control tag {TARGET_EPC} not yet obtained, cannot turn on relay at this moment")
                else:
                    # 满足条件，设定初始温度并启动水泵
                    initial_temperature = latest_target_temperature
                    target_temperature = initial_temperature - TARGET_DROP_C
                    
                    print("\n========== Manually starting temperature difference control ==========")
                    print(f"Control Tag: {TARGET_EPC}")
                    print(f"Temperature at command input: {initial_temperature:.1f}°C")
                    print(f"Auto-off temperature: {target_temperature:.1f}°C or lower")
                    
                    relay_on(arduino)
                    relay_is_on = True
                    print("======================================================================")

            time.sleep(MEASUREMENT_INTERVAL)

    except KeyboardInterrupt:
        print("\nProgram stopped by user")
    except serial.SerialException as error:
        print(f"\n❌ Serial error: {error}")
    except Exception as error:
        print(f"\n❌ Runtime error: {error}")
    finally:
        # 清理工作，确保程序退出时安全关闭硬件设备
        if arduino is not None and arduino.is_open:
            try:
                print("\nExecuting safe relay shutdown...")
                relay_off(arduino)
                time.sleep(0.2)
            except serial.SerialException:
                print("⚠ Failed to send OFF command to Arduino")
            arduino.close()
            print("✅ Arduino serial port closed")

        if rfid is not None and rfid.is_open:
            rfid.close()
        print("✅ RFID serial port closed")

if __name__ == "__main__":
    main()