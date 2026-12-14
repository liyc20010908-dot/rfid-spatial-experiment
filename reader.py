import threading,queue,time,random,math
ANTENNAS=(1,2,3)
DETECT_ATTEMPTS=3

def normalize_epc(text: str) -> str:
    return "".join(str(text).split()).upper()

def detect_reader_port() -> str:
    """Prefill the reader port: USB-serial adapters (usbserial) first."""
    try:
        from serial.tools import list_ports

        devices = [
            p.device
            for p in list_ports.comports()
            if "usb" in p.device.lower() or "acm" in p.device.lower()
        ]
    except Exception:
        return ""
    for device in devices:
        if "usbserial" in device.lower():
            return device
    return devices[0] if devices else ""

class ReaderWorker(threading.Thread):
    """Hardware acquisition loop: auto-detect antennas, then poll them.

    Detection is functional, not electrical: a port counts as CONNECTED
    when a tag answers on it during the startup sweep (calibration
    phase or temperature phase). The polling rotation only visits the
    active set, which the UI can change live via set_active_antennas().
    """

    def __init__(
        self,
        port: str,
        whitelist: set,
        accept_all: bool,
        reads_per_visit: int,
        events: queue.Queue,
        initial_active: list,
    ):
        super().__init__(daemon=True)
        self.port = port
        self.whitelist = whitelist
        self.accept_all = accept_all
        self.reads_per_visit = max(1, reads_per_visit)
        self.events = events
        self.stop_requested = threading.Event()
        self.redetect_requested = threading.Event()
        self.active_antennas: list = sorted(
            {a for a in initial_active if a in ANTENNAS}
        ) or [1]
        self._switch_warned: set = set()

    # ------------------------------------------------------------ API
    def emit(self, event_type: str, **payload) -> None:
        self.events.put({"type": event_type, **payload})

    def set_active_antennas(self, antennas) -> None:
        cleaned = sorted({a for a in antennas if a in ANTENNAS})
        self.active_antennas = cleaned
        self.emit(
            "log",
            message="Polling set changed to: "
            + (", ".join(f"Ant{a}" for a in cleaned) if cleaned else "(none)"),
        )

    def request_redetect(self) -> None:
        self.redetect_requested.set()

    # -------------------------------------------------------- internals
    def _activate_antenna(self, core, rfid, antenna: int) -> bool:
        ok = False
        try:
            frames = core.send_command(rfid, core.build_set_antenna_command(antenna))
            ok = core.command_succeeded(frames)
        except Exception:
            ok = False
        self.emit("antenna", antenna=antenna, ok=ok)
        if not ok and antenna not in self._switch_warned:
            self._switch_warned.add(antenna)
            self.emit(
                "log",
                message=(
                    f"Ant{antenna}: switch command was not ACKed - "
                    "readings on this port cannot be trusted."
                ),
            )
        return ok

    def _apply_detection(self, detected):
        self.emit('detection', detected=detected, active=list(self.active_antennas), fallback=False)

    def _detect_temperatures(self, core, rfid, calibration_database, detected):
        """Temperature-phase detection for ports not yet proven."""
        for antenna in ANTENNAS:
            if self.stop_requested.is_set():
                return
            if detected.get(antenna) is None or detected.get(antenna):
                continue
            self._activate_antenna(core, rfid, antenna)
            for _ in range(DETECT_ATTEMPTS):
                if self.stop_requested.is_set():
                    return
                temperatures, sensor_result, _e, _m = core.acquire_temperatures(
                    rfid, calibration_database, configure_select=False
                )
                if temperatures or sensor_result.tag_response_count > 0:
                    detected[antenna] = True
                    break

    def _redetect(self, core, rfid, calibration_database) -> None:
        self.emit("log", message="Re-detecting antennas...")
        detected: dict = {}
        for antenna in ANTENNAS:
            if self.stop_requested.is_set():
                return
            if not self._activate_antenna(core, rfid, antenna):
                detected[antenna] = None
                continue
            detected[antenna] = False
            result, _n = core.acquire_calibrations(rfid, calibration_database)
            if result.tag_response_count > 0 or result.data:
                detected[antenna] = True
        core.configure_sensor_select(rfid)
        self._detect_temperatures(core, rfid, calibration_database, detected)
        self._apply_detection(detected)

    def run(self) -> None:
        try:
            import serial

            import aaa_core as core
        except Exception as exc:  # pyserial or core missing
            self.emit("fatal", message=f"Failed to load serial/core modules: {exc}")
            return

        rfid = None
        calibration_database: dict = {}
        empty_rounds = 0
        last_calibration_time = 0.0
        try:
            self.emit("log", message=f"Connecting to RFID reader: {self.port}")
            rfid = serial.Serial(
                port=self.port,
                baudrate=core.RFID_BAUDRATE,
                timeout=0.1,
                write_timeout=1,
            )
            if self.stop_requested.wait(0.2):
                return
            rfid.reset_input_buffer()
            rfid.reset_output_buffer()

            if not core.initialize_reader(rfid):
                raise RuntimeError("RFID reader initialization failed.")

            self.emit(
                "log",
                message=(
                    "Detecting antennas: put a tag in front of the array. "
                    "Sweeping Ant1, Ant2, Ant3 (calibration phase)..."
                ),
            )
            detected: dict = {}
            for antenna in ANTENNAS:
                if self.stop_requested.is_set():
                    return
                if not self._activate_antenna(core, rfid, antenna):
                    detected[antenna] = None
                    continue
                detected[antenna] = False
                for _ in range(core.CALIBRATION_STARTUP_ATTEMPTS):
                    result, _n = core.acquire_calibrations(
                        rfid, calibration_database
                    )
                    if result.tag_response_count > 0 or result.data:
                        detected[antenna] = True
                    if self.stop_requested.is_set():
                        return
            last_calibration_time = time.monotonic()
            if not core.configure_sensor_select(rfid):
                raise RuntimeError("Sensor Select setup failed.")
            self._detect_temperatures(core, rfid, calibration_database, detected)
            self._apply_detection(detected)
            self.emit("running")
            self.emit("log", message="Scanning started.")

            while not self.stop_requested.is_set():
                if self.redetect_requested.is_set():
                    self.redetect_requested.clear()
                    self._redetect(core, rfid, calibration_database)
                    last_calibration_time = time.monotonic()
                active = list(self.active_antennas)
                if not active:
                    self.stop_requested.wait(0.2)
                    continue
                round_responses = 0
                for antenna in active:
                    if self.stop_requested.is_set():
                        break
                    if not self._activate_antenna(core, rfid, antenna):
                        raise RuntimeError(f'Ant{antenna}切换失败，本次测量不能继续')
                    for _visit in range(self.reads_per_visit):
                        if self.stop_requested.is_set():
                            break
                        query_started = time.monotonic()
                        temperatures, sensor_result, _parse_errors, missing_cal = (
                            core.acquire_temperatures(
                                rfid, calibration_database, configure_select=False
                            )
                        )
                        now = time.monotonic()
                        round_responses += sensor_result.tag_response_count
                        readings = {}
                        present = []
                        for epc, data in sensor_result.data.items():
                            e = normalize_epc(epc)
                            present.append(e)
                            if self.accept_all or e in self.whitelist:
                                rssi = (data[3] & 31) if len(data) >= 4 else None
                                # Zero is an invalid on-chip measurement, not zero RF power.
                                if rssi == 0: rssi = None
                                readings[e] = {'rssi': rssi,
                                    'temperature': temperatures.get(epc, (None, None))[0]}
                        self.emit('presence', epcs=present, at=now)
                        self.emit('poll', at=now, started_at=query_started,
                                  antenna=antenna, epcs=present,
                                  sensor_epcs=[e for e, r in readings.items() if r['rssi'] is not None])
                        if readings:
                            self.emit('readings', readings=readings, at=now, started_at=query_started, antenna=antenna)
                        if missing_cal and now - last_calibration_time > 3.0:
                            core.acquire_calibrations(rfid, calibration_database)
                            core.configure_sensor_select(rfid)
                            last_calibration_time = now
                if round_responses == 0:
                    empty_rounds += 1
                    if empty_rounds == core.REAPPLY_SENSOR_SELECT_AFTER_EMPTY_CYCLES:
                        core.configure_sensor_select(rfid)
                    if empty_rounds >= core.REINITIALIZE_AFTER_EMPTY_CYCLES:
                        self.emit("log", message="Re-initializing reader...")
                        core.initialize_reader(rfid)
                        core.configure_sensor_select(rfid)
                        empty_rounds = 0
                else:
                    empty_rounds = 0
        except Exception as exc:
            if not self.stop_requested.is_set():
                self.emit("fatal", message=str(exc))
        finally:
            if rfid is not None:
                try:
                    rfid.close()
                except Exception:
                    pass
            self.emit("stopped")


class DemoWorker(threading.Thread):
    """Illustrative simulation; no performance prediction, no hardware control."""
    def __init__(self,events,reads_per_visit=1):
        super().__init__(daemon=True);self.events=events;self.stop_requested=threading.Event()
        self.active_antennas=[1];self.nodes=[];self.distance=1.5;self.angle=0.;self.speed=0.;self.bind_epc=None
        self.spray_at=None;self.rng=random.Random(713);self.reads_per_visit=reads_per_visit
    def set_active_antennas(self,ports):self.active_antennas=list(ports)
    def geometry(self,nodes,distance,angle=0,speed=0):
        self.nodes=list(nodes);self.distance=distance;self.angle=angle;self.speed=speed
    def run(self):
        self.events.put(dict(type='running'));i=0
        while not self.stop_requested.is_set():
            ports=list(self.active_antennas)
            if not ports:self.stop_requested.wait(.1);continue
            ant=ports[(i//self.reads_per_visit)%len(ports)];i+=1;start=time.monotonic()
            if self.stop_requested.wait(.12):break
            now=time.monotonic();readings={}
            if self.bind_epc:readings[self.bind_epc]=dict(rssi=12,temperature=30.)
            else:
                for n in list(self.nodes):
                    x=n.get('x_m',0);z=n.get('z_m',1)
                    strength=15-3*(self.distance-1.5)-.045*abs(self.angle)-abs(x)*2-abs(z-1)*2+self.rng.gauss(0,.8)+(ant-1)*.4
                    probability=max(.03,min(.98,.96-.13*(self.distance-1.5)-.004*abs(self.angle)-.1*self.speed-abs(x)*.08))
                    if self.rng.random()<probability:
                        cooling=0 if self.spray_at is None else min(1.2,max(0,now-self.spray_at)*.045/(1+abs(x)))
                        readings[n['epc']]=dict(rssi=max(1,min(31,round(strength))),temperature=30-cooling+self.rng.gauss(0,.035))
            self.events.put(dict(type='presence',epcs=list(readings),at=now))
            self.events.put(dict(type='poll',started_at=start,at=now,antenna=ant,epcs=list(readings),sensor_epcs=list(readings)))
            if readings:self.events.put(dict(type='readings',readings=readings,at=now,started_at=start,antenna=ant))
        self.events.put(dict(type='stopped'))
