"""Structured fields for the MSV monthly project review sheet."""


def field(name, label, kind="text", choices=()):
    return {"kind": "field", "name": name, "label": label, "input_kind": kind, "choices": choices}


def text(value):
    return {"kind": "text", "text": value}


def table(title, headers, rows):
    return {"title": title, "headers": headers, "rows": rows}


def review_points(prefix, points):
    rows = []
    for index, point in enumerate(points, 1):
        row_key = f"{prefix}_{index:02d}"
        rows.append({"cells": [
            text(index),
            text(point),
            field(f"{row_key}_site", "Site input", "textarea"),
            field(f"{row_key}_action", "Remarks, action and owner", "textarea"),
        ]})
    return table(
        "Review points",
        ["#", "Review point (verify against contract / RFP)", "Site input to be filled", "Remarks, action and owner"],
        rows,
    )


def register_rows(prefix, labels, columns):
    rows = []
    for index, label in enumerate(labels, 1):
        row_key = f"{prefix}_{index:02d}"
        cells = [text(label)]
        for column in columns:
            cells.append(field(f"{row_key}_{column['key']}", column["label"], column.get("kind", "text"), column.get("choices", ())))
        rows.append({"cells": cells})
    return rows


CONTRACT_TYPE_CHOICES = [
    ("PSSA", "PSSA"), ("GC", "General Consultant (GC)"),
    ("PMS", "Project Management Services (PMS)"), ("AE", "Authority Engineer (AE)"),
    ("NA", "NA"), ("Nil", "Nil"),
]
RAG_CHOICES = [("Red", "Red"), ("Amber", "Amber"), ("Green", "Green"), ("NA", "NA"), ("Nil", "Nil")]
YPN_CHOICES = [("Y", "Y — Yes"), ("P", "P — Partial"), ("N", "N — No"), ("NA", "NA"), ("Nil", "Nil")]
ISSUE_CATEGORIES = [(code, code) for code in ("M", "T", "C", "Q", "S", "P")] + [("NA", "NA"), ("Nil", "Nil")]
RISK_RATINGS = [(value, value) for value in ("High", "Medium", "Low")] + [("NA", "NA"), ("Nil", "Nil")]


DELIVERABLES = [
    "Inception Report", "Quality Assurance Plan (QAP)", "MPR — Monthly Progress Report",
    "DPR — Detailed Project Report", "QPR — Quarterly Progress Report", "PMIS / PMP set-up and modules",
    "Survey / feasibility / design reports", "GAD, structural and other designs",
    "Estimates, BOQ, tender documents", "Any other contractual deliverable",
]

MANPOWER_CATEGORIES = [
    "Team Leader", "Resident Engineers (REs)", "Engineers — Civil / Track",
    "Engineers — Electrical / OHE", "Engineers — S&T / Signal / Telecom", "Design / CAD / Draftsman",
    "Survey and field staff", "Quality / Safety officers", "Office Manager, Admin and Accounts",
    "Support staff (office / messenger)", "TOTAL",
]

CONTRACT_OBLIGATIONS = [
    ("Mobilisation and man-month schedule", "Deployment as per month-wise schedule agreed"),
    ("Key personnel", "Named TL / REs deployed; replacement only with prior approval"),
    ("Deliverable schedule", "Submission dates and approval cycle as per contract"),
    ("Reporting", "MPR / DPR / QPR frequency, format and distribution"),
    ("KPI / SLA", "Contract KPIs and service levels achieved"),
    ("Insurance, PBG and guarantees", "Valid, adequate and renewed in time"),
    ("Statutory and labour compliance", "PF / ESI, minimum wages, labour licence for deployed staff"),
    ("Sub-consultancy / vendors", "Engaged only as permitted; client approval on record"),
    ("Data, IP and confidentiality", "Data security, IP rights, confidentiality obligations"),
    ("Records and PMIS access", "Records maintained; PMIS accessible to client"),
    ("Meetings and minutes", "Review / coordination meetings held and minutes circulated"),
    ("Training and knowledge transfer", "Client staff training and handover of know-how as per contract"),
    ("Exit / demobilisation and handover", "Handover of records, data and assets; completion certificate"),
]


SECTIONS = [
    {
        "title": "1. Project Identification and Contract Profile",
        "tables": [table("Project and contract profile", ["Profile item", "Details", "Profile item", "Details"], [
            {"cells": [text("Project name and code"), {"kind": "project"}, text("Railway / client (zone, division, PD/CAO)"), field("p_client", "Railway / client")]},
            {"cells": [text("Contract type (PSSA / GC / PMS / AE)"), field("p_contract_type", "Contract type", "select", CONTRACT_TYPE_CHOICES), text("LoA / Agreement number and date"), field("p_loa", "LoA / Agreement number and date")]},
            {"cells": [text("Scope of work and area (km, stations, sections)"), field("p_scope", "Scope and area", "textarea"), text("Contract value (₹ Cr) and pricing mode"), field("p_contract_value", "Value and pricing mode")]},
            {"cells": [text("Date of start"), field("p_start_date", "Date of start"), text("Completion: original / current after EoT"), field("p_completion", "Original and current completion")]},
            {"cells": [text("Team Leader (name, since)"), field("p_team_leader", "Team Leader"), text("Office Manager and REs (names, locations)"), field("p_om_res", "Office Manager and REs")]},
            {"cells": [text("Manpower sanctioned / deployed (contract)"), field("p_manpower", "Manpower sanctioned / deployed"), text("Site offices (number, location)"), field("p_site_offices", "Site offices")]},
            {"cells": [text("Review period and date of meeting"), {"kind": "review_month"}, text("Present: site / HO / Railway"), field("p_present", "Present at meeting")]},
            {"cells": [text("Pending actions of last review (closed / total)"), field("p_pending_actions", "Pending actions"), text("Overall status: Red / Amber / Green"), field("p_overall_status", "Overall status", "select", RAG_CHOICES)]},
        ])],
    },
    {
        "title": "2. Physical Progress and Deliverables",
        "tables": [
            review_points("s2", [
                "Progress against contract schedule: planned vs actual (% and milestone-wise); slippage in months with reasons",
                "Critical activities / deliverables due in next 3 months and their readiness",
                "Inputs pending from Railway causing delay (drawings, data, approvals, land, possessions, access)",
                "Man-month consumption vs schedule (cumulative) and balance scope",
                "Status of key technical submissions: Inception Report, QAP, MPR, DPR, QPR, PMIS / PMP",
                "Deployment of TL and Office Manager as per contract (full-time / part-time, client objection)",
            ]),
            table("Deliverables and submission register", ["Deliverable (contract reference)", "Due date", "Submitted on", "Client approval", "Observations pending / action"], register_rows(
                "s2_deliverable", DELIVERABLES, [
                    {"key": "due", "label": "Due date"}, {"key": "submitted", "label": "Submitted on"},
                    {"key": "approval", "label": "Client approval"}, {"key": "action", "label": "Observations / action", "kind": "textarea"},
                ],
            )),
        ],
    },
    {
        "title": "3. Manpower Deployment, HR and Welfare",
        "tables": [
            table("Manpower deployment register", ["Category (as per contract)", "Sanctioned", "Deployed", "Shortfall / variation", "Remarks (names, location, key personnel status)"], register_rows(
                "s3_manpower", MANPOWER_CATEGORIES, [
                    {"key": "sanctioned", "label": "Sanctioned"}, {"key": "deployed", "label": "Deployed"},
                    {"key": "shortfall", "label": "Shortfall / variation"}, {"key": "remarks", "label": "Remarks", "kind": "textarea"},
                ],
            )),
            review_points("s3", [
                "Scope of variation for additional manpower: proposal / CoS reference, approval stage, value and time effect",
                "Replacement of key personnel: requests made, effected, pending — Railway approval obtained?",
                "Manpower replacement / shortfall / attendance: attendance %, absenteeism, leave and vacation plan",
                "Salary payment status (month, date, mode), arrears, and statutory compliance (PF, ESI, insurance, minimum wages)",
                "Attrition, retention of key staff, accommodation and welfare issues",
                "Major manpower issues: Administrative / Logistics / Technical / Leave / Salary / Attendance / Vehicles, with impact",
            ]),
        ],
    },
    {
        "title": "4. Contractual and Commercial",
        "tables": [
            review_points("s4", [
                "Change of Scope (CoS) / variations: raised, approved, value and time effect, pending level",
                "Extension of Time (EoT): grounds, date of application, delay analysis, present status",
                "Additional / out-of-scope services sought by Railway and position of man-month entitlement",
                "Deductions on payment: LD / penalty, shortfall in deployment, non-submission of reports, others",
                "Show cause / notice / advisory / cautionary letters: date, subject, reply, status",
                "NCRs and penalty letters: issued / received, reply filed, corrective and preventive action",
                "Insurance, PBG / bank guarantee and agreement validity; renewals due",
                "Compliance with contract KPIs / SLAs and deliverable-linked payment conditions",
                "Claims, compensation events, disputes / arbitration, top 3 risks with mitigation",
                "Contract correspondence pending reply from MSV and Railway, with ageing",
                "Sub-consultancy / vendor engagements and contracts: permitted, approved, performing",
            ]),
            table("Contract obligation and compliance register", ["Obligation (contract clause)", "Requirement", "Y / P / N", "Evidence and remarks"], [
                {"cells": [text(obligation), text(requirement), field(f"s4_obligation_{i:02d}_status", "Y / P / N", "select", YPN_CHOICES), field(f"s4_obligation_{i:02d}_evidence", "Evidence and remarks", "textarea")]}
                for i, (obligation, requirement) in enumerate(CONTRACT_OBLIGATIONS, 1)
            ]),
        ],
    },
    {
        "title": "5. Payment Realisation and Cash Flow",
        "tables": [
            table("Payment summary", ["Contract value (₹ Cr)", "Value of work done", "Billed", "Certified", "Received", "Outstanding over 90 days"], [
                {"cells": [field("s5_contract_value", "Contract value"), field("s5_work_done", "Value of work done"), field("s5_billed", "Billed"), field("s5_certified", "Certified"), field("s5_received", "Received"), field("s5_outstanding_90", "Outstanding over 90 days")]}
            ]),
            review_points("s5", [
                "Bills raised (numbers / ₹), under certification, certified, paid; outstanding with ageing (>30 / 60 / 90 days)",
                "Deductions made and reasons; recovery of mobilisation advance; retention / security deduction",
                "Payment realisation % against billing; expected inflow next month",
                "Invoices held up for documentation / GST / TDS / e-invoice issues; action to clear",
                "Reconciliation: man-months billed vs deployed, and deliverable-wise payment milestones",
                "Bill-passing issues at Railway (accounts / finance), escalation done and outcome",
            ]),
        ],
    },
    {"title": "6. Quality Assurance and Benchmarks", "tables": [review_points("s6", [
        "QAP prepared, approved and implemented; inspection / test records maintained",
        "Quality benchmarks and KPIs defined for the assignment; performance against each",
        "NCRs raised (own / Railway / audit): total, closed, pending; root cause and preventive action",
        "Design and document checks, proof checking, code / RDSO compliance, third-party vetting",
        "Client, audit and ISO / IMS observations; closure evidence",
        "Document control, record keeping, data security and backup",
    ])]},
    {"title": "7. Safety, Health and Environment", "tables": [review_points("s7", [
        "Safety protocols / plan in place; safety officer deployment; induction and PPE records",
        "Toolbox talks, training, safety audit score and observations",
        "Incidents, near-misses and accidents: report, investigation and closure",
        "Safety of field and survey teams: track possession, block, work near running lines, road safety",
        "Emergency response plan, first aid, health and welfare of site staff",
        "Statutory compliance: labour licence, contract labour returns, environment requirements",
    ])]},
    {"title": "8. Logistics, IT and Office Establishment", "tables": [review_points("s8", [
        "Vehicles: sanctioned / available / hired, breakdowns, log books, fuel and driver issues",
        "IT: laptops, internet, printers; software licences (AutoCAD, Primavera / MS Project, PMIS) validity",
        "Furniture, office / site-office set-up, rent and utilities",
        "Consumables, stationery, printing; day-to-day expenses, petty cash and vouchers pending",
        "Travel, lodging and boarding; asset register, insurance and physical verification",
        "ID cards / Railway entry passes for staff; access issues at site",
    ])]},
    {"title": "9. Technical Visits, Reporting and PMIS / PMP Utilisation", "tables": [review_points("s9", [
        "Visits by TL: planned vs actual, visit reports submitted, observations closed",
        "Visits by REs and engineers: section coverage, visit reports and follow-up",
        "Visits by ED / Project Coordinators: observations, minutes and action-taken status",
        "Utilisation of PMIS / PMP module: modules live, timely data updates, MIS generated",
        "Gaps in PMIS / PMP: training needs, customisation, client access",
        "Timeliness and quality of MPR / DPR / QPR; presentation made to Railway",
    ])]},
    {"title": "10. Client and Contractor Relations, Communication", "tables": [review_points("s10", [
        "Relations with Railway (client): coordination meetings held, minutes, pending decisions",
        "Relations with contractors / vendors: instructions issued, compliance, disputes",
        "Communications with contractor and client: pending letters both ways, ageing and owner",
        "Site coordination issues: possessions, drawings, land, utilities, other agencies",
        "Matters requiring escalation to functional head / Railway head / ED",
    ])]},
    {"title": "11. Best Practices, Benchmarks and Challenges", "tables": [review_points("s11", [
        "Best practices adopted at site (innovation, digitisation, time / cost saving) with measurable benefit",
        "Benchmarks set or achieved (quality, safety, productivity, response time) vs other MSV projects",
        "Major challenges faced and support required from HO (technical, contractual, financial, HR)",
        "Learnings replicable across other MSV projects",
    ])]},
    {
        "title": "12. Key Issues for Decision at the Review",
        "help": "List only matters that cannot be closed at site level. Categories: M Manpower, T Technical, C Contractual, Q Quality, S Safety, P Payment.",
        "tables": [table("Issues requiring a decision", ["#", "Issue and impact (time / cost / quality)", "Category", "Decision / support required", "From (HO / Railway)"], [
            {"cells": [text(i), field(f"s12_issue_{i:02d}_impact", "Issue and impact", "textarea"), field(f"s12_issue_{i:02d}_category", "Category", "select", ISSUE_CATEGORIES), field(f"s12_issue_{i:02d}_decision", "Decision / support", "textarea"), field(f"s12_issue_{i:02d}_from", "From (HO / Railway)")]}
            for i in range(1, 6)
        ])],
    },
    {
        "title": "13. Risk Register (Top Risks)",
        "tables": [table("Risk register", ["#", "Risk and likely impact", "Rating", "Mitigation taken / proposed", "Owner and date"], [
            {"cells": [text(i), field(f"s13_risk_{i:02d}_impact", "Risk and impact", "textarea"), field(f"s13_risk_{i:02d}_rating", "Rating", "select", RISK_RATINGS), field(f"s13_risk_{i:02d}_mitigation", "Mitigation", "textarea"), field(f"s13_risk_{i:02d}_owner", "Owner and date")]}
            for i in range(1, 6)
        ])],
    },
    {
        "title": "14. Action Plan, Decisions and Closure",
        "tables": [table("Action plan", ["#", "Issue discussed / decision", "Responsibility", "Target date", "Status / remarks"], [
            {"cells": [text(i), field(f"s14_action_{i:02d}_issue", "Issue / decision", "textarea"), field(f"s14_action_{i:02d}_owner", "Responsibility"), field(f"s14_action_{i:02d}_date", "Target date"), field(f"s14_action_{i:02d}_status", "Status / remarks", "textarea")]}
            for i in range(1, 13)
        ])],
    },
    {
        "title": "Sign-off and Distribution",
        "tables": [table("Review sign-off", ["Prepared by (TL, site)", "Reviewed by (Functional Head / ED)", "Date", "Next review"], [
            {"cells": [field("sign_prepared_by", "Prepared by"), field("sign_reviewed_by", "Reviewed by"), field("sign_date", "Date"), field("sign_next_review", "Next review")]}
        ])],
        "help": "Distribution: Project Coordinator, Functional Heads, Railway Heads and ED (MSV). Retain a copy in the project file.",
    },
]


def iter_fields():
    for section in SECTIONS:
        for grid in section["tables"]:
            for row in grid["rows"]:
                for cell in row["cells"]:
                    if cell["kind"] == "field":
                        yield cell


FIELD_SPECS = list(iter_fields())
