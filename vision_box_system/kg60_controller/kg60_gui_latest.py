"""
MSIS Robotics - KG60 Dual Controller Testbench

Place this file beside:
    kg60_controller.py
    kg60-box.yaml
    kg60-plc.yaml

Run:
    python kg60_gui.py
"""

import queue
import threading
import tkinter as tk
from tkinter import ttk
from pathlib import Path

import yaml
from loguru import logger
from kg60_controller.kg60_controller import KG60Controller


BASE_DIR = Path(__file__).resolve().parent
BOX_CONFIG = BASE_DIR / "kg60-box.yaml"
PLC_CONFIG = BASE_DIR / "kg60-plc.yaml"
GUI_SIGNAL_CONFIG = BASE_DIR / "kg60-gui-signals.yaml"

NUM_DIN = 6
NUM_DOUT = 8
POLL_MS = 600


# Friendly signal names -------------------------------------------------------
BOX_LABELS = {
    "vision_box_cylinder_down": "Vision Box Cylinder Down",
    "vision_box_cylinder_up": "Vision Box Cylinder Up",
    "vision_box_cover_close": "Vision Box Cover Close",
    "vision_box_cover_open": "Vision Box Cover Open",
}

PLC_EN = {
    "gantry_ready": "Non-Interference Signal",
    "gantry_input_product_completed": "Material Input Completion Signal",
    "gantry_remove_product_completed": "Material Discharge Completion Signal",
    "gantry_2nd_stage_arrived": "Vision Secondary Work Location Arrival Signal",
    "gantry_input_product_request": "Material Input Request Signal",
    "gentry_material_discharge_request": "Material Discharge Request Signal",
    "gantry_vision_first_stage_completed": "Vision First Completion Signal",
}

PLC_KO = {
    "gantry_ready": "비간섭 신호",
    "gantry_input_product_completed": "소재 투입 완료 신호",
    "gantry_remove_product_completed": "소재 배출 완료 신호",
    "gantry_2nd_stage_arrived": "비전 2차 작업 위치 도착 신호",
    "gantry_input_product_request": "소재 투입 요청 신호",
    "gentry_material_discharge_request": "소재 배출 요청 신호",
    "gantry_vision_first_stage_completed": "비전 1차 완료 신호",
}


def prettify(name):
    return name.replace("_", " ").strip().title()


def normalize_states(values, count):
    """Accept dict/list/tuple and normalize to {channel: bool}."""
    if values is None:
        return None

    if isinstance(values, dict):
        result = {}
        for ch in range(count):
            if ch in values:
                result[ch] = bool(values[ch])
            elif str(ch) in values:
                result[ch] = bool(values[str(ch)])
        return result

    if isinstance(values, (list, tuple)):
        return {i: bool(v) for i, v in enumerate(values[:count])}

    return None


class ControllerPanel:
    def __init__(self, parent, root, title, config_path, kind):
        self.root = root
        self.title = title
        self.config_path = Path(config_path)
        self.kind = kind  # "plc" or "box"

        with open(self.config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)

        # PLC channel names/assignments are intentionally kept in a
        # GUI-only config. Changing din/dout there moves the displayed
        # signal to another channel without touching controller logic.
        if self.kind == "plc":
            with open(GUI_SIGNAL_CONFIG, "r", encoding="utf-8") as f:
                gui_config = yaml.safe_load(f) or {}
            self.gui_signals = gui_config.get("plc", {})
        else:
            self.gui_signals = self.config.get("signals", {})

        self.ip = str(self.config["kg60"]["ip"])
        self.controller = KG60Controller(self.config_path, logger=logger)

        self.stop_event = threading.Event()
        self.write_queue = queue.Queue()

        self.input_state_labels = {}
        self.output_state_labels = {}
        self.output_buttons = {}

        self.input_names = self._channel_names("inputs", NUM_DIN)
        self.output_names = self._channel_names("outputs", NUM_DOUT)

        self._build_ui(parent)
        self.worker = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker.start()

    def _display_name(self, key, data=None):
        if self.kind == "plc":
            if isinstance(data, dict) and data.get("name"):
                return str(data["name"])
            english = PLC_EN.get(key, prettify(key))
            korean = PLC_KO.get(key)
            if korean:
                return f"({korean}) {english}"
            return english
        return BOX_LABELS.get(key, prettify(key))

    def _channel_names(self, section, count):
        channel_key = "din" if section == "inputs" else "dout"
        signals = self.gui_signals.get(section, {})
        grouped = {ch: [] for ch in range(count)}

        for key, data in signals.items():
            ch = data.get(channel_key)
            if ch not in grouped:
                continue

            name = self._display_name(key, data)

            # For BOX outputs, make the intended ON/OFF meaning visible.
            if section == "outputs" and "value" in data:
                name += " [ON]" if bool(data["value"]) else " [OFF]"

            grouped[ch].append(name)

        result = {}
        for ch in range(count):
            if grouped[ch]:
                result[ch] = " / ".join(grouped[ch])
            else:
                result[ch] = "(미할당) Unassigned" if self.kind == "plc" else "Unassigned"
        return result

    def _build_ui(self, parent):
        self.frame = ttk.Frame(parent, padding=12)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(2, weight=1)

        top = ttk.Frame(self.frame)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)

        ttk.Label(top, text=self.title, style="ControllerTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.connection_label = ttk.Label(
            top, text="● Connecting...", style="Connecting.TLabel"
        )
        self.connection_label.grid(row=0, column=1, sticky="e")

        ttk.Label(
            self.frame, text=f"IP: {self.ip}", style="IPAddress.TLabel"
        ).grid(row=1, column=0, sticky="w", pady=(2, 10))

        notebook = ttk.Notebook(self.frame)
        notebook.grid(row=2, column=0, sticky="nsew")

        in_tab = ttk.Frame(notebook, padding=10)
        out_tab = ttk.Frame(notebook, padding=10)
        notebook.add(in_tab, text="Inputs")
        notebook.add(out_tab, text="Outputs")

        self._build_inputs(in_tab)
        self._build_outputs(out_tab)

        self.action_label = ttk.Label(
            self.frame, text="Ready", style="Action.TLabel"
        )
        self.action_label.grid(row=3, column=0, sticky="w", pady=(8, 0))

    def _build_inputs(self, parent):
        parent.columnconfigure(1, weight=1)

        ttk.Label(parent, text="Channel", style="TableHeader.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 6)
        )
        ttk.Label(parent, text="Signal", style="TableHeader.TLabel").grid(
            row=0, column=1, sticky="w", pady=(0, 6)
        )
        ttk.Label(parent, text="Status", style="TableHeader.TLabel").grid(
            row=0, column=2, sticky="e", padx=(12, 0), pady=(0, 6)
        )

        # IMPORTANT: every DIN0..DIN5 gets a live status, even Unassigned.
        for din in range(NUM_DIN):
            ttk.Label(parent, text=f"DIN{din}", style="Channel.TLabel").grid(
                row=din + 1, column=0, sticky="w", padx=(0, 12), pady=6
            )
            ttk.Label(
                parent, text=self.input_names[din], wraplength=410
            ).grid(row=din + 1, column=1, sticky="w", pady=6)

            status = ttk.Label(
                parent,
                text="--",
                width=7,
                anchor="center",
                style="UnknownState.TLabel",
            )
            status.grid(row=din + 1, column=2, sticky="e", padx=(12, 0), pady=6)
            self.input_state_labels[din] = status

    def _build_outputs(self, parent):
        parent.columnconfigure(1, weight=1)

        ttk.Label(parent, text="Channel", style="TableHeader.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 6)
        )
        ttk.Label(parent, text="Signal", style="TableHeader.TLabel").grid(
            row=0, column=1, sticky="w", pady=(0, 6)
        )
        ttk.Label(parent, text="Status", style="TableHeader.TLabel").grid(
            row=0, column=2, sticky="e", padx=(12, 8), pady=(0, 6)
        )
        ttk.Label(parent, text="Manual Control", style="TableHeader.TLabel").grid(
            row=0, column=3, columnspan=2, pady=(0, 6)
        )

        # IMPORTANT: every DOUT0..DOUT7 gets readback + ON/OFF buttons,
        # even if the YAML says it is Unassigned.
        for dout in range(NUM_DOUT):
            row = dout + 1

            ttk.Label(parent, text=f"DOUT{dout}", style="Channel.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, 12), pady=5
            )
            ttk.Label(
                parent, text=self.output_names[dout], wraplength=350
            ).grid(row=row, column=1, sticky="w", pady=5)

            status = ttk.Label(
                parent,
                text="--",
                width=7,
                anchor="center",
                style="UnknownState.TLabel",
            )
            status.grid(row=row, column=2, sticky="e", padx=(12, 8), pady=5)
            self.output_state_labels[dout] = status

            on_btn = ttk.Button(
                parent,
                text="ON",
                width=7,
                command=lambda ch=dout: self.request_write(ch, True),
            )
            on_btn.grid(row=row, column=3, padx=3, pady=5)

            off_btn = ttk.Button(
                parent,
                text="OFF",
                width=7,
                command=lambda ch=dout: self.request_write(ch, False),
            )
            off_btn.grid(row=row, column=4, padx=3, pady=5)

            self.output_buttons[dout] = (on_btn, off_btn)

    def request_write(self, dout, value):
        self.write_queue.put((int(dout), bool(value)))
        self.action_label.config(
            text=f"DOUT{dout}: sending {'ON' if value else 'OFF'}..."
        )

    def _worker_loop(self):
        try:
            try:
                self.controller.connect()
            except Exception as exc:
                logger.error(f"{self.title} initial connection error: {exc}")

            while not self.stop_event.is_set():
                # Process all queued output commands.
                while not self.stop_event.is_set():
                    try:
                        dout, value = self.write_queue.get_nowait()
                    except queue.Empty:
                        break

                    try:
                        result = self.controller.write_output(dout, value)
                        self._after(self._write_result, dout, value, result)
                    except Exception as exc:
                        logger.error(f"{self.title} DOUT{dout} write error: {exc}")
                        self._after(
                            self.action_label.config,
                            text=f"DOUT{dout}: write failed",
                        )

                inputs = None
                outputs = None

                try:
                    inputs = normalize_states(
                        self.controller.read_inputs(), NUM_DIN
                    )
                except Exception as exc:
                    logger.error(f"{self.title} input read error: {exc}")

                try:
                    read_outputs = getattr(self.controller, "read_outputs", None)
                    if callable(read_outputs):
                        outputs = normalize_states(read_outputs(), NUM_DOUT)
                except Exception as exc:
                    logger.error(f"{self.title} output read error: {exc}")

                connected = self._is_connected()
                self._after(self._apply_snapshot, connected, inputs, outputs)

                self.stop_event.wait(POLL_MS / 1000.0)
        finally:
            try:
                self.controller.disconnect()
            except Exception:
                pass

    def _is_connected(self):
        try:
            return bool(self.controller.is_connected())
        except Exception:
            return False

    def _after(self, callback, *args, **kwargs):
        try:
            self.root.after(0, lambda: callback(*args, **kwargs))
        except (tk.TclError, RuntimeError):
            pass

    def _write_result(self, dout, value, result):
        # Some controller implementations return None on success.
        if result is False:
            self.action_label.config(text=f"DOUT{dout}: write failed")
        else:
            self.action_label.config(
                text=f"DOUT{dout}: commanded {'ON' if value else 'OFF'}"
            )

    def _apply_snapshot(self, connected, inputs, outputs):
        if connected:
            self.connection_label.config(
                text="● Connected", style="Connected.TLabel"
            )
        else:
            self.connection_label.config(
                text="● Disconnected", style="Disconnected.TLabel"
            )

        for din in range(NUM_DIN):
            value = None if inputs is None else inputs.get(din)
            self._set_state(self.input_state_labels[din], value)

        for dout in range(NUM_DOUT):
            value = None if outputs is None else outputs.get(dout)
            self._set_state(self.output_state_labels[dout], value)

        # Buttons are enabled whenever the controller is connected.
        button_state = "normal" if connected else "disabled"
        for on_btn, off_btn in self.output_buttons.values():
            on_btn.config(state=button_state)
            off_btn.config(state=button_state)

    @staticmethod
    def _set_state(label, value):
        if value is True:
            label.config(text="ON", style="OnState.TLabel")
        elif value is False:
            label.config(text="OFF", style="OffState.TLabel")
        else:
            label.config(text="--", style="UnknownState.TLabel")

    def stop(self):
        self.stop_event.set()


class KG60GUI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("MSIS Robotics - Controllers Testbench")
        self.root.geometry("1320x790")
        self.root.minsize(1100, 680)

        self._styles()

        header = ttk.Frame(self.root, padding=(20, 14, 20, 10))
        header.pack(fill="x")

        ttk.Label(
            header, text="MSIS Robotics", style="MainTitle.TLabel"
        ).pack()
        ttk.Label(
            header, text="Controllers Testbench", style="Subtitle.TLabel"
        ).pack(pady=(2, 0))

        body = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self.plc = ControllerPanel(
            body,
            self.root,
            "PLC Controller",
            PLC_CONFIG,
            "plc",
        )
        self.plc.frame.grid(row=0, column=0, sticky="nsew", padx=(0, 5))

        self.box = ControllerPanel(
            body,
            self.root,
            "BOX Controller",
            BOX_CONFIG,
            "box",
        )
        self.box.frame.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(
            "MainTitle.TLabel",
            font=("Segoe UI", 24, "bold"),
            foreground="#159447",
        )
        style.configure(
            "Subtitle.TLabel",
            font=("Segoe UI", 11),
            foreground="#4F6B8A",
        )
        style.configure(
            "ControllerTitle.TLabel", font=("Segoe UI", 15, "bold")
        )
        style.configure(
            "IPAddress.TLabel", font=("Segoe UI", 10), foreground="#4F5965"
        )
        style.configure("TableHeader.TLabel", font=("Segoe UI", 9, "bold"))
        style.configure("Channel.TLabel", font=("Consolas", 10, "bold"))
        style.configure(
            "Action.TLabel", font=("Segoe UI", 9), foreground="#4F5965"
        )

        style.configure(
            "Connected.TLabel",
            font=("Segoe UI", 10, "bold"),
            foreground="#16803C",
        )
        style.configure(
            "Connecting.TLabel",
            font=("Segoe UI", 10, "bold"),
            foreground="#9A6A00",
        )
        style.configure(
            "Disconnected.TLabel",
            font=("Segoe UI", 10, "bold"),
            foreground="#B42318",
        )

        style.configure(
            "OnState.TLabel",
            font=("Segoe UI", 9, "bold"),
            foreground="#16803C",
        )
        style.configure(
            "OffState.TLabel",
            font=("Segoe UI", 9, "bold"),
            foreground="#B42318",
        )
        style.configure(
            "UnknownState.TLabel",
            font=("Segoe UI", 9, "bold"),
            foreground="#777777",
        )

    def close(self):
        self.plc.stop()
        self.box.stop()
        self.root.after(150, self.root.destroy)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    KG60GUI().run()
