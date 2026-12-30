"""services/letter_templates.py — ready letters every office starts with. Users add their own beside them."""


def _p(*lines):
    return "".join(f'<p dir="rtl" style="text-align: right;">{line}</p>' for line in lines)


def _GAP(text):
    return f'<span style="background-color:#FEF08A;">[{text}]</span>'


_OPEN = "يسعدنا أن نتقدم إلى سيادتكم بخالص التحية والتقدير وأطيب التمنيات بموفور الصحة والعافية"

BUILT_IN = {
    "invitation": {
        "name": "دعوة لحضور فعالية",
        "icon": "bi-calendar-event",
        "subject": "دعوة لحضور فعالية",
        "body": _p(
            _OPEN,
            f"ويسرنا دعوة سيادتكم لحضور {_GAP('اسم الفعالية')}، وذلك يوم {_GAP('اليوم والتاريخ')} "
            f"في تمام الساعة {_GAP('الساعة')} بمقر {_GAP('المكان')}.",
            "ويشرفنا حضور سيادتكم لما يمثله من دعم وتقدير لهذه الفعالية.",
        ),
    },
    "room": {
        "name": "طلب حجز قاعة",
        "icon": "bi-door-open",
        "subject": "طلب حجز قاعة",
        "body": _p(
            _OPEN,
            f"ونرجو من سيادتكم التكرم بالموافقة على حجز {_GAP('اسم القاعة أو المدرج')} يوم {_GAP('اليوم والتاريخ')} "
            f"من الساعة {_GAP('من')} حتى الساعة {_GAP('إلى')}، وذلك لإقامة {_GAP('الغرض من الحجز')}، "
            f"بعدد حضور متوقع {_GAP('العدد')}.",
        ),
    },
    "purchase": {
        "name": "طلب شراء",
        "icon": "bi-cart",
        "subject": "طلب شراء مستلزمات",
        "body": _p(_OPEN, f"ونرجو من سيادتكم التكرم بالموافقة على شراء المستلزمات الآتية اللازمة لـ {_GAP('الغرض')}:")
        + '<table data-design="navy" dir="rtl"><tbody><tr><td>م</td><td>الصنف</td><td>الكمية</td><td>ملاحظات</td></tr>'
        + "".join(f"<tr><td>{i}</td><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td></tr>" for i in (1, 2, 3))
        + "</tbody></table>"
        + _p("وذلك طبقاً للإجراءات المالية والإدارية المتبعة."),
    },
}
