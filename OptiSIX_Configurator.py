import re
import shutil
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

APP = "OptiSIX Configurator"
BG = "#0d1421"
PANEL = "#151f30"
CARD = "#1b293d"
CARD2 = "#22334b"
TEXT = "#edf3ff"
MUTED = "#9aabc0"
BLUE = "#3988f5"
GREEN = "#35bd86"
ORANGE = "#dca84f"
RED = "#d96b6b"

# En este INI, 1 = DESACTIVAR el efecto y 0 = mantenerlo habilitado.
EFFECTS = {
    "Sombras": [
        ("Sombras principales", "DisableMainShadows"),
        ("Sombras de contacto del mundo", "DisableWorldContactShadows"),
        ("Sombras de personajes", "DisablePedContactShadows"),
        ("Sombras de luces locales", "DisableLocalLightShadows"),
    ],
    "Iluminación y reflejos": [
        ("Ray Tracing", "DisableRayTracing"),
        ("Reflejos en pantalla (SSR)", "DisableScreenSpaceReflections"),
        ("Bloom", "DisableBloom"),
        ("Destellos de lente", "DisableLensFlares"),
        ("Coronas de luces", "DisableLightCoronas"),
        ("Exposición local", "DisableLocalExposure"),
    ],
    "Clima y efectos": [
        ("Nubes", "DisableClouds"),
        ("Cúpula del cielo", "DisableSkyDome"),
        ("Distorsión por calor", "DisableHeatHaze"),
        ("Bordes borrosos", "DisableBlurredEdges"),
        ("Distorsión turbulenta", "DisableTurbulentDistortion"),
        ("Desenfoque de movimiento", "DisableMotionBlur"),
    ],
    "Mundo y personajes": [
        ("Charcos", "DisablePuddles"),
        ("Espuma del agua", "DisableWaterFoam"),
        ("Dispersión subsuperficial", "DisableSubsurfaceScattering"),
    ],
}

def profile(disabled, lod, texture, scale):
    d = {key: 0 for group in EFFECTS.values() for _, key in group}
    d.update({key: 1 for key in disabled})
    d.update(LODReduction=lod, TextureReduction=texture, RenderScale=scale)
    return d

PROFILES = {
    "ORIGINAL": profile([], 0, 0, 100),
    "LITE": profile([
        "DisableMainShadows", "DisableWorldContactShadows",
        "DisablePedContactShadows", "DisableLocalLightShadows",
        "DisableRayTracing", "DisableClouds", "DisableSkyDome",
        "DisableMotionBlur", "DisableSubsurfaceScattering"
    ], 0, 0, 75),
    "ULTRA LITE": profile([
        "DisableMainShadows", "DisableWorldContactShadows",
        "DisablePedContactShadows", "DisableLocalLightShadows",
        "DisableRayTracing", "DisableScreenSpaceReflections",
        "DisableClouds", "DisableSkyDome", "DisableMotionBlur",
        "DisableBloom", "DisableLensFlares", "DisableLightCoronas",
        "DisableHeatHaze", "DisableBlurredEdges",
        "DisableTurbulentDistortion", "DisableLocalExposure",
        "DisablePuddles", "DisableWaterFoam",
        "DisableSubsurfaceScattering"
    ], 3, 1, 50),
    "POTATO": profile([
        "DisableMainShadows", "DisableWorldContactShadows",
        "DisablePedContactShadows", "DisableLocalLightShadows",
        "DisableRayTracing", "DisableScreenSpaceReflections",
        "DisableClouds", "DisableSkyDome", "DisableMotionBlur",
        "DisableBloom", "DisableLensFlares", "DisableLightCoronas",
        "DisableHeatHaze", "DisableBlurredEdges",
        "DisableTurbulentDistortion", "DisableLocalExposure",
        "DisablePuddles", "DisableWaterFoam",
        "DisableSubsurfaceScattering"
    ], 3, 2, 33),
}

def read_ini(path):
    values = {}
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = line.strip()
        if "=" in s and not s.startswith((";", "#")):
            k, v = s.split("=", 1)
            values[k.strip()] = v.split(";", 1)[0].strip()
    return values

def write_ini(path, changes):
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines(keepends=True)
    found = set()
    result = []
    for line in lines:
        raw = line.rstrip("\r\n")
        m = re.match(r"^(\s*)([A-Za-z0-9_]+)(\s*=\s*)([^;\r\n]*)(.*)$", raw)
        if m and m.group(2) in changes:
            key = m.group(2)
            ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            line = f"{m.group(1)}{key}{m.group(3)}{changes[key]}{m.group(5)}{ending}"
            found.add(key)
        result.append(line)
    missing = {k: v for k, v in changes.items() if k not in found}
    if missing:
        if result and not result[-1].endswith(("\n", "\r")):
            result[-1] += "\n"
        result.append("\n; Opciones añadidas por OptiSIX Configurator\n")
        result.extend(f"{k}={v}\n" for k, v in missing.items())
    path.write_text("".join(result), encoding="utf-8")

class ScrollFrame(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        self.scroll = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scroll.pack(side="right", fill="y")

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP)
        self.geometry("960x790")
        self.minsize(830, 680)
        self.configure(bg=BG)
        self.path = None
        self.values = {}
        self.effect_rows = {}
        self.lod = tk.StringVar(value="0")
        self.texture = tk.StringVar(value="0")
        self.scale = tk.StringVar(value="75")
        self.status = tk.StringVar(value="Abrí tu OptiSIX.ini para empezar.")
        self.current_profile = tk.StringVar(value="PERSONALIZADO")
        self.build()
        for candidate in (Path.cwd() / "OptiSIX.ini", Path.home() / "Desktop" / "OptiSIX.ini"):
            if candidate.exists():
                self.load(candidate)
                break

    def label(self, parent, text, size=10, color=TEXT, bold=False):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color,
                        font=("Segoe UI", size, "bold" if bold else "normal"))

    def button(self, parent, text, command, color=CARD2, fg=TEXT):
        return tk.Button(parent, text=text, command=command, bg=color, fg=fg,
                         activebackground=BLUE, activeforeground="white",
                         relief="flat", bd=0, padx=13, pady=9,
                         cursor="hand2", font=("Segoe UI", 9, "bold"))

    def build(self):
        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=24, pady=(18, 12))
        top_line = tk.Frame(header, bg=BG)
        top_line.pack(fill="x")
        self.label(top_line, "OPTISIX", 23, TEXT, True).pack(side="left")
        self.label(top_line, "GRAPHICS CONFIGURATOR  /  V2", 9, MUTED, True).pack(side="left", padx=12, pady=(10, 0))
        self.label(header, "Configurá los efectos del INI sin editarlo a mano.", 10, MUTED).pack(anchor="w")

        filebar = tk.Frame(self, bg=PANEL, padx=12, pady=10)
        filebar.pack(fill="x", padx=24, pady=(0, 12))
        self.file_label = self.label(filebar, "Ningún INI seleccionado", 9, MUTED)
        self.file_label.pack(side="left", fill="x", expand=True)
        self.button(filebar, "Abrir INI", self.open_ini).pack(side="right", padx=3)
        self.button(filebar, "Buscar carpeta del juego", self.choose_folder, BLUE).pack(side="right", padx=3)

        profile_card = tk.Frame(self, bg=PANEL, padx=14, pady=12)
        profile_card.pack(fill="x", padx=24, pady=(0, 12))
        row = tk.Frame(profile_card, bg=PANEL)
        row.pack(fill="x")
        self.label(row, "PERFILES RÁPIDOS", 11, TEXT, True).pack(side="left")
        self.label(row, "Elegí un perfil para cargar sus valores; después guardalo.", 9, MUTED).pack(side="left", padx=12)
        buttons = tk.Frame(profile_card, bg=PANEL)
        buttons.pack(fill="x", pady=(10, 0))
        for name, desc in [
            ("ORIGINAL", "Calidad base"),
            ("LITE", "Equilibrado"),
            ("ULTRA LITE", "Más recortes"),
            ("POTATO", "Mínimos gráficos"),
        ]:
            item = tk.Frame(buttons, bg=CARD, padx=9, pady=8)
            item.pack(side="left", fill="x", expand=True, padx=3)
            self.label(item, name, 10, TEXT, True).pack(anchor="w")
            self.label(item, desc, 8, MUTED).pack(anchor="w", pady=(2, 6))
            self.button(item, "SELECCIONAR", lambda n=name: self.apply_profile(n), CARD2).pack(fill="x")

        main = tk.Frame(self, bg=BG)
        main.pack(fill="both", expand=True, padx=24, pady=(0, 10))
        left = tk.Frame(main, bg=PANEL, padx=14, pady=14)
        left.pack(side="left", fill="y", padx=(0, 10))
        self.label(left, "CALIDAD", 11, TEXT, True).pack(anchor="w", pady=(0, 8))
        self.add_choice(left, "LOD Reduction", self.lod, ["0", "1", "2", "3"])
        self.add_choice(left, "Texture Reduction", self.texture, ["0", "1", "2", "3", "4"])
        self.add_choice(left, "Render Scale (%)", self.scale, ["100", "90", "80", "75", "67", "60", "50", "40", "33", "25"])
        self.label(left, "GUÍA RÁPIDA", 10, TEXT, True).pack(anchor="w", pady=(18, 6))
        self.label(left, "LOD: 3 = menos distancia de detalle.\nTexturas: 4 = más reducción.\nRender Scale: menor = menos resolución interna.", 8, MUTED).pack(anchor="w")
        self.label(left, "ATENCIÓN", 10, ORANGE, True).pack(anchor="w", pady=(18, 5))
        self.label(left, "Texturas muy reducidas pueden romper misiones o elementos del juego.", 8, MUTED, False).pack(anchor="w")

        right = tk.Frame(main, bg=PANEL, padx=14, pady=12)
        right.pack(side="left", fill="both", expand=True)
        heading = tk.Frame(right, bg=PANEL)
        heading.pack(fill="x", pady=(0, 8))
        self.label(heading, "EFECTOS GRÁFICOS", 11, TEXT, True).pack(side="left")
        self.label(heading, "1 = desactivado  •  0 = activado", 8, ORANGE).pack(side="right")
        scroll = ScrollFrame(right)
        scroll.pack(fill="both", expand=True)
        for category, items in EFFECTS.items():
            card = tk.Frame(scroll.inner, bg=CARD, padx=10, pady=8)
            card.pack(fill="x", pady=4)
            self.label(card, category, 9, "#8dbbff", True).pack(anchor="w", pady=(0, 5))
            for title, key in items:
                line = tk.Frame(card, bg=CARD)
                line.pack(fill="x", pady=3)
                self.label(line, title, 9, TEXT).pack(side="left", fill="x", expand=True)
                state = self.label(line, "ACTIVADO", 8, GREEN, True)
                state.pack(side="left", padx=8)
                btn = self.button(line, "Desactivar", lambda k=key: self.toggle(k), CARD2)
                btn.pack(side="right")
                self.effect_rows[key] = (state, btn)

        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", padx=24, pady=(0, 6))
        self.button(footer, "APLICAR Y GUARDAR", self.save, BLUE).pack(side="left", padx=(0, 7))
        self.button(footer, "RECARGAR INI", self.reload).pack(side="left", padx=3)
        self.button(footer, "RESTAURAR BACKUP", self.restore).pack(side="right")
        tk.Label(self, textvariable=self.status, bg=BG, fg="#6bd6a5",
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=26, pady=(0, 12))
        self.refresh_effects()

    def add_choice(self, parent, title, var, options):
        self.label(parent, title, 9, MUTED).pack(anchor="w", pady=(6, 2))
        menu = tk.OptionMenu(parent, var, *options)
        menu.config(bg=CARD2, fg=TEXT, activebackground=BLUE, activeforeground="white",
                    highlightthickness=0, relief="flat", width=17)
        menu["menu"].config(bg=CARD2, fg=TEXT)
        menu.pack(fill="x")

    def toggle(self, key):
        self.values[key] = 0 if self.values.get(key, 0) else 1
        self.current_profile.set("PERSONALIZADO")
        self.refresh_effects()

    def refresh_effects(self):
        for key, (state, btn) in self.effect_rows.items():
            if self.values.get(key, 0):
                state.config(text="DESACTIVADO", fg=ORANGE)
                btn.config(text="Activar")
            else:
                state.config(text="ACTIVADO", fg=GREEN)
                btn.config(text="Desactivar")

    def open_ini(self):
        name = filedialog.askopenfilename(filetypes=[("OptiSIX.ini", "*.ini"), ("Todos", "*.*")])
        if name:
            self.load(Path(name))

    def choose_folder(self):
        folder = filedialog.askdirectory(title="Elegí la carpeta raíz del juego")
        if folder:
            p = Path(folder) / "OptiSIX.ini"
            if p.is_file():
                self.load(p)
            else:
                messagebox.showerror(APP, "No se encontró OptiSIX.ini en esa carpeta.")

    def load(self, path):
        self.path = Path(path)
        self.file_label.config(text=str(self.path))
        self.reload()

    def reload(self):
        if not self.path or not self.path.is_file():
            messagebox.showwarning(APP, "Primero abrí un OptiSIX.ini.")
            return
        data = read_ini(self.path)
        self.values = {key: int(data.get(key, "0") or 0) for group in EFFECTS.values() for _, key in group}
        self.lod.set(data.get("LODReduction", "0"))
        self.texture.set(data.get("TextureReduction", "0"))
        self.scale.set(data.get("RenderScale", "100"))
        self.current_profile.set("PERSONALIZADO")
        self.refresh_effects()
        self.status.set("Valores leídos desde el INI.")

    def apply_profile(self, name):
        data = PROFILES[name]
        self.values = {key: int(data.get(key, 0)) for group in EFFECTS.values() for _, key in group}
        self.lod.set(str(data["LODReduction"]))
        self.texture.set(str(data["TextureReduction"]))
        self.scale.set(str(data["RenderScale"]))
        self.current_profile.set(name)
        self.refresh_effects()
        disabled = sum(self.values.values())
        total = len(self.values)
        self.status.set(f"Perfil {name} cargado: {disabled} de {total} efectos desactivados. Todavía falta guardar.")

    def save(self):
        if not self.path or not self.path.is_file():
            messagebox.showwarning(APP, "Primero abrí el OptiSIX.ini de la carpeta del juego.")
            return
        backup = self.path.with_suffix(".ini.configurator.bak")
        try:
            if not backup.exists():
                shutil.copy2(self.path, backup)
            changes = {key: str(value) for key, value in self.values.items()}
            changes.update(LODReduction=self.lod.get(),
                           TextureReduction=self.texture.get(),
                           RenderScale=self.scale.get())
            write_ini(self.path, changes)
            self.status.set(f"Guardado correctamente: perfil {self.current_profile.get()}. Backup: {backup.name}")
            messagebox.showinfo(APP, "¡Listo! Se guardó OptiSIX.ini y se conservó una copia de seguridad.")
        except Exception as exc:
            messagebox.showerror(APP, f"No se pudo guardar el INI:\n{exc}")

    def restore(self):
        if not self.path:
            messagebox.showwarning(APP, "Primero abrí un OptiSIX.ini.")
            return
        backup = self.path.with_suffix(".ini.configurator.bak")
        if not backup.is_file():
            messagebox.showinfo(APP, "Todavía no hay un backup creado por este configurador.")
            return
        if messagebox.askyesno(APP, "¿Restaurar la copia de seguridad? Se reemplazará el INI actual."):
            shutil.copy2(backup, self.path)
            self.reload()
            self.status.set("Copia de seguridad restaurada.")

if __name__ == "__main__":
    App().mainloop()
