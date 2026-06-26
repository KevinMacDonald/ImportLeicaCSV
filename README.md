# ![](./resources/32x32@2x.png) Import Leica CSV for Autodesk Fusion

This is an [Autodesk Fusion](http://fusion360.autodesk.com/) add-in that imports a **Leica CSV survey export** into a sketch: a point for every measurement, the **point number shown as a label** in the design space, and all of the row's **metadata stored on each point**.

It is built on top of Hans Kellner's *Import CSV Points* add-in (see [Credits](#credits)), and the original generic CSV / pattern / pipe features still work — see [Inherited generic CSV features](#inherited-generic-csv-features) below.

## Leica CSV format

The add-in auto-detects a Leica file by its **header row**, which must contain (in any order) at least the columns `POINT`, `X`, `Y`, and `Z`. The sample export looks like this:

<pre>
POINT,Date,Time,File name,Horizontal angle,Unit,Vertical angle,Unit,Distance,Unit,X,Y,Z
1,2026-06-24,16-08-50,/storage/DXF/.../IMG_..._1.jpg,252.750198,"deg",64.861099,"deg",27.8835,"m",0.000000,-0.000000,0.000000
2,2026-06-24,16-09-19,/storage/DXF/.../IMG_..._2.jpg,241.309677,"deg",67.558197,"deg",31.0448,"m",-6.379145,-0.000000,0.005886
</pre>

See [`LeicaSample.csv`](./LeicaSample.csv) for a full example.

What the add-in does with each row:

| Column(s) | Used for |
|-----------|----------|
| `X`, `Y`, `Z` | Sketch point geometry. Values are in **meters** and converted to Fusion's internal units. Mapped straight through: **X→X, Y→Y, Z→Z**. |
| `POINT` | The visible **number label** (sketch text) next to the point. |
| All columns | Stored as **attributes** on the sketch point (attribute group `LeicaImport`) — saved with the document and retrievable via the API. |

### Notes & current behaviour

- **Labels are flat sketch text.** They are real, saved geometry, but sketch text is planar, so a label sits on the sketch's plane (z = 0 for an XY sketch) rather than floating at the point's true height. The point geometry itself is fully 3D.
- **Label size** is chosen automatically from the extent of the imported points (about 1.5% of the bounding-box diagonal).
- **Metadata is stored, not shown on hover.** Fusion has no native tooltip for custom data, so the attributes are saved on each point but aren't displayed when you click. The point *number* is the visible, always-on piece of information.
- The header's repeated `Unit` columns collapse into a single `Unit` attribute (they are constant — `deg`/`deg`/`m`).
- The linked JPG path is stored in the `File name` attribute, but Fusion cannot display the photo itself when selecting a point.

## Installation

Please see the most recent install instructions here:

https://knowledge.autodesk.com/support/fusion-360/troubleshooting/caas/sfdcarticles/sfdcarticles/How-to-install-an-ADD-IN-and-Script-in-Fusion-360.html

Installing the add-in into the Fusion AddIns folder lets it be found automatically and listed in *Scripts and Add-Ins*.

### Mac Add-Ins Folder

```
"$HOME/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/"
```

### Windows Add-Ins Folder

```
"C:\Users\%YOUR_USER_NAME%\AppData\Roaming\Autodesk\Autodesk Fusion 360\API\AddIns"
```

### Manual Install

1. Locate the AddIns folder for your platform (above).
1. Create a folder inside it named **`ImportLeicaCSV`** — this name must match the `ImportLeicaCSV.py` and `ImportLeicaCSV.manifest` files.
1. Place all of the add-in files in this folder.
1. Start Fusion and open the *Scripts and Add-Ins* dialog. The **ImportLeicaCSV** add-in should be listed; run it.

> Alternatively, place the folder anywhere you like (e.g. Documents) and add it manually with the "+" button in the *Scripts and Add-Ins* list. It will not appear automatically when stored outside the AddIns folder.

## Usage

1. Enter the Model environment.
1. Run the **Import Leica CSV** command from the Insert dropdown.
1. In the settings dialog:
    - **Show Point Number Labels** — toggle the number labels on or off.
    - **Sketch** — select an existing sketch, or leave empty to create a new one.
    - **Construction Plane** — used only when no sketch is selected. The Leica import places labels on the XY plane, so XY is recommended.
1. Click OK, choose your Leica `.csv` file in the file dialog, and the points, labels, and metadata are created on a new "Leica Points" sketch.

> The Units and Style options in the dialog are inherited from the original add-in and apply to the generic (non-Leica) CSV files described below. Leica files are always imported as points in meters.

---

## Inherited generic CSV features

Any CSV **without** a Leica header is handled by the original *Import CSV Points* logic: bare `X,Y[,Z]` coordinate rows, blank-line separated sequences, and the `spiral` / `spiralcube` / `pipes` / `circle` commands. The sample files in [`samples/`](./samples) exercise these. The original behaviour and options:

- **Units** — units of the CSV coordinate values.
- **Style** — Points, Lines, Fitted Splines, or the experimental Solid Body (clones a selected body at each point).
- **Patterns** — `spiral` / `spiralcube` command rows generate point sets (see `spiral.csv`, `spiralcube.csv`).
- **Pipes** — `pipes, OuterRadius[, InnerRadius]` sweeps a pipe along the created lines/splines (see the `*_pipes.csv` samples).
- **Circles** — `circle,x,y,radius` or `circle,x,y,z,radius`.

## Issues

- The script does not support UTF-8 encoded files. For example, Excel supports saving both UTF-8 and non-UTF-8 encoded CSV files. Choose the non-UTF-8.
- A large number of points can take a long time to import.

## Credits

- Based on **Import CSV Points** by [@hanskellner](https://github.com/hanskellner).
- 2019.07.29 : [@caseymtimm](https://github.com/caseymtimm) pointed out feet -> cm conversion was incorrect. Submitted fix.
- 2021.04.22 : [@HaikVasil](https://github.com/HaikVasil) provided fix for creating connecting lines. Also the suggestion to add Pipes support.
