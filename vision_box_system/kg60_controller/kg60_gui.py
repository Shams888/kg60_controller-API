"""
KG60 Dual Controller GUI Testbench

Place this file next to:
- kg60_controller.py
- kg60-box.yaml
- kg60-plc.yaml

Run:
    python kg60_gui.py
"""

import tkinter as tk
from tkinter import ttk
from pathlib import Path
import yaml

from loguru import logger
from kg60_controller.kg60_controller import KG60Controller


BASE_DIR = Path(__file__).parent
BOX_CONFIG = BASE_DIR / "kg60-box.yaml"
PLC_CONFIG = BASE_DIR / "kg60-plc.yaml"


class KG60Panel:
    def __init__(self, parent, name, config_path):
        self.name = name
        self.config_path = config_path

        with open(config_path, "r") as f:
            self.config = yaml.safe_load(f)

        self.controller = KG60Controller(config_path, logger=logger)

        self.frame = ttk.LabelFrame(parent, text=name, padding=10)
        self.frame.pack(side="left", fill="both", expand=True, padx=10, pady=10)

        ip = self.config["kg60"]["ip"]

        self.status = ttk.Label(
            self.frame,
            text=f"Disconnected\nIP: {ip}"
        )
        self.status.pack()

        self.input_labels = {}
        self.output_buttons = []

        self.build_inputs()
        self.build_outputs()

        self.controller.connect()

    def build_inputs(self):
        ttk.Label(self.frame, text="INPUTS", font=("Arial", 11, "bold")).pack(pady=5)

        inputs = self.config.get("signals", {}).get("inputs", {})

        for name, data in inputs.items():
            din = data.get("din")

            row = ttk.Frame(self.frame)
            row.pack(fill="x", pady=2)

            ttk.Label(
                row,
                text=f"Din{din}: {name}",
                width=32
            ).pack(side="left")

            state = ttk.Label(row, text="OFF")
            state.pack(side="right")

            self.input_labels[din] = state

        for din in range(6):
            if din not in self.input_labels:
                row = ttk.Frame(self.frame)
                row.pack(fill="x", pady=2)
                ttk.Label(row, text=f"Din{din}: Unassigned").pack(side="left")

    def build_outputs(self):
        ttk.Label(self.frame, text="OUTPUTS", font=("Arial", 11, "bold")).pack(pady=8)

        outputs = self.config.get("signals", {}).get("outputs", {})

        for name, data in outputs.items():
            dout = data.get("dout")

            row = ttk.Frame(self.frame)
            row.pack(fill="x", pady=3)

            ttk.Label(
                row,
                text=f"Dout{dout}: {name}",
                width=32
            ).pack(side="left")

            ttk.Button(
                row,
                text="ON",
                command=lambda d=dout: self.write_output(d, True)
            ).pack(side="left", padx=2)

            ttk.Button(
                row,
                text="OFF",
                command=lambda d=dout: self.write_output(d, False)
            ).pack(side="left", padx=2)

        assigned = [x.get("dout") for x in outputs.values()]

        for dout in range(8):
            if dout not in assigned:
                row = ttk.Frame(self.frame)
                row.pack(fill="x", pady=2)
                ttk.Label(row, text=f"Dout{dout}: Unassigned").pack(side="left")

    def write_output(self, dout, value):
        self.controller.write_output(dout, value)

    def update(self):
        connected = self.controller.is_connected()

        ip = self.config["kg60"]["ip"]

        self.status.config(
            text=f"{'Connected' if connected else 'Disconnected'}\nIP: {ip}"
        )

        inputs = self.controller.read_inputs()

        if inputs:
            for din, label in self.input_labels.items():
                label.config(
                    text="ON" if inputs.get(din, False) else "OFF"
                )


class KG60GUI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("MSIS Robotics - Controllers Testbench")
        self.root.geometry("1100x700")

        ttk.Label(
            self.root,
            text="MSIS Robotics",
            font=("Arial", 22, "bold")
        ).pack(pady=10)

        ttk.Label(
            self.root,
            text="Controllers Testbench",
            font=("Arial", 12)
        ).pack()

        container = ttk.Frame(self.root)
        container.pack(fill="both", expand=True)

        self.plc = KG60Panel(
            container,
            "KG60-PLC\n192.168.11.200",
            PLC_CONFIG
        )

        self.box = KG60Panel(
            container,
            "KG60-BOX\n192.168.21.200",
            BOX_CONFIG
        )

        self.refresh()

        self.root.protocol(
            "WM_DELETE_WINDOW",
            self.close
        )

    def refresh(self):
        self.plc.update()
        self.box.update()
        self.root.after(1000, self.refresh)

    def close(self):
        self.plc.controller.disconnect()
        self.box.controller.disconnect()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    KG60GUI().run()
