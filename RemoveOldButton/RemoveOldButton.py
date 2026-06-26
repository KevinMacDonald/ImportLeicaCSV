#Author-Kevin MacDonald
#Description-One-shot cleanup: removes the leftover "Import CSV Points / Import Leica CSV" button from the Insert panel.

import adsk.core, adsk.fusion, traceback

# This is the command id shared by both the original add-in and the Leica version.
_CMD_ID = 'hanskellner_insert_csv_points_id'
_INSERT_PANEL_ID = 'InsertPanel'


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface

        removed = []

        # Delete the button control from the Insert panel.
        insertPanel = ui.allToolbarPanels.itemById(_INSERT_PANEL_ID)
        if insertPanel:
            btnControl = insertPanel.controls.itemById(_CMD_ID)
            if btnControl:
                btnControl.deleteMe()
                removed.append('Insert panel button')

        # Delete the command definition so it can't be recreated this session.
        cmdDef = ui.commandDefinitions.itemById(_CMD_ID)
        if cmdDef:
            cmdDef.deleteMe()
            removed.append('command definition')

        if removed:
            ui.messageBox('Removed: ' + ', '.join(removed) + '.')
        else:
            ui.messageBox('Nothing found to remove (already clean).')

    except:
        if ui:
            ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))
