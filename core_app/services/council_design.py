"""
services/council_design.py
How each department's council looks: the colours and logos of its own Word template. Used by the minutes,
the screen, the members' phones and the invitations, so that they all match the department's letters.
"""
from offices import get_office_by_code

# bar: committee bars and label cells, with bar_text on them; accent: highlighted words and lines; soft: light cells; logos: left to right
DESIGNS = {
    "ESSIC": dict(bar="292558", bar_text="FFFFFF", accent="A07A1C", soft="EEEDF5", navy="292558", logos=("essic_1", "essic_2")),
    "CSED": dict(bar="947D27", bar_text="000000", accent="947D27", soft="F4EFDC", navy="0F1C2E", logos=("vice_dean_1", "vice_dean_2", "vice_dean_3")),
    "AIE": dict(bar="1F4E79", bar_text="FFFFFF", accent="1F4E79", soft="E8EFF6", navy="0B2545", logos=("aie_1", "aie_2", "aie_3")),
}


def design_of(office_code):
    office = get_office_by_code(office_code)
    return {"code": office["code"], "name": office["name"], **DESIGNS.get(office["code"], DESIGNS["CSED"])}
