"""Export a completed monthly review into the supplied editable Word sheet."""

import re
from io import BytesIO
from pathlib import Path

from docx import Document as WordDocument

from .monthly_review_schema import SECTIONS


TEMPLATE_PATH = Path(__file__).with_name("docx_templates") / "MSV_Monthly_Project_Review_Sheet.docx"
TABLE_SCHEMA_GROUPS = [
    [0], [1], [2], [3, 4], [5], [6], [7, 8], [9], [10], [11], [12], [13], [14], [15], [16], [17],
]


def _logical_cells(row):
    cells = []
    seen = set()
    for cell in row.cells:
        identity = id(cell._tc)
        if identity not in seen:
            cells.append(cell)
            seen.add(identity)
    return cells


def _set_cell_text(cell, value):
    value = str(value or "")
    paragraphs = cell.paragraphs
    paragraph = paragraphs[0] if paragraphs else cell.add_paragraph()
    runs = paragraph.runs
    if runs:
        runs[0].text = value
        for run in runs[1:]:
            run.text = ""
    elif value:
        paragraph.add_run(value)
    for extra in paragraphs[1:]:
        for run in extra.runs:
            run.text = ""


def _cell_value(cell, review):
    if cell["kind"] == "field":
        return (review.responses or {}).get(cell["name"], "")
    if cell["kind"] == "project":
        return f"{review.project.code} — {review.project.name}"
    if cell["kind"] == "review_month":
        return review.review_month.strftime("%B %Y")
    return cell.get("text", "")


def _populate_grid(word_table, grid, review, row_offset):
    has_header = grid["title"] != "Project and contract profile"
    if has_header:
        header_cells = _logical_cells(word_table.rows[row_offset])
        if len(header_cells) != len(grid["headers"]):
            raise ValueError(f"Word template header changed for {grid['title']}.")
        row_offset += 1

    for data_row in grid["rows"]:
        if row_offset >= len(word_table.rows):
            raise ValueError(f"Word template has too few rows for {grid['title']}.")
        target_cells = _logical_cells(word_table.rows[row_offset])
        if len(target_cells) != len(data_row["cells"]):
            raise ValueError(f"Word template columns changed for {grid['title']} row {row_offset + 1}.")
        for target_cell, schema_cell in zip(target_cells, data_row["cells"]):
            if schema_cell["kind"] != "text":
                _set_cell_text(target_cell, _cell_value(schema_cell, review))
        row_offset += 1
    return row_offset


def _fill_signoff(document, review):
    values = review.responses or {}
    paragraph_values = {
        "Prepared by (TL, site):": [values.get("sign_prepared_by", ""), values.get("sign_reviewed_by", ""), values.get("sign_date", "")],
        "Distribution:": [values.get("sign_next_review", "")],
    }
    for paragraph in document.paragraphs:
        for marker, replacements in paragraph_values.items():
            if not paragraph.text.startswith(marker):
                continue
            joined = "".join(run.text for run in paragraph.runs)
            iterator = iter(replacements)

            def replace_placeholder(match):
                value = next(iterator, "")
                return value if value else match.group(0)

            updated = re.sub(r"_{5,}", replace_placeholder, joined)
            if paragraph.runs:
                paragraph.runs[0].text = updated
                for run in paragraph.runs[1:]:
                    run.text = ""
            break


def build_monthly_review_docx(review):
    document = WordDocument(TEMPLATE_PATH)
    schema_tables = [grid for section in SECTIONS for grid in section["tables"]]
    if len(document.tables) != len(TABLE_SCHEMA_GROUPS):
        raise ValueError("The monthly review Word template has an unexpected number of tables.")

    for word_table, schema_indexes in zip(document.tables, TABLE_SCHEMA_GROUPS):
        row_offset = 0
        for schema_index in schema_indexes:
            row_offset = _populate_grid(word_table, schema_tables[schema_index], review, row_offset)
        if row_offset != len(word_table.rows):
            raise ValueError(f"The monthly review Word template has unfilled rows in table {word_table}.")

    _fill_signoff(document, review)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def monthly_review_filename(review):
    project_code = re.sub(r"[^A-Za-z0-9_-]+", "_", review.project.code).strip("_") or "project"
    return f"MSV_Monthly_Project_Review_{project_code}_{review.review_month:%Y-%m}.docx"
