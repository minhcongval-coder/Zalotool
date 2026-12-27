"""Export campaign reports (.xlsx) and saved contacts (.vcf vCard)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.vn_parser import CustomerRecord, render_alias_template


@dataclass
class SendResultRow:
    index: int
    full_name: str
    phone: str
    carrier: str
    msg_status: str
    label_status: str
    friend_status: str
    alias_status: str
    timestamp: str
    detail: str
    unit_code: str = ""


def export_report_xlsx(rows: List[SendResultRow], out_path: str | Path) -> Path:
    """Create a color-coded Excel summary + detailed campaign report."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Báo cáo gửi Zalo"

    # Title block
    ws.merge_cells("A1:J1")
    ws["A1"] = f"BÁO CÁO CHIẾN DỊCH ZALO CÁ NHÂN ({datetime.now().strftime('%d/%m/%Y %H:%M')})"
    ws["A1"].font = Font(name="Segoe UI", size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="0068FF")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    headers = [
        "STT", "Tên khách hàng", "SĐT chuẩn VN", "Nhà mạng",
        "Trạng thái gửi tin", "Phân loại Zalo", "Kết bạn",
        "Lưu tên gợi nhớ", "Thời gian", "Ghi chú chi tiết",
    ]
    ws.append(headers)
    header_fill = PatternFill("solid", fgColor="E8F2FF")
    header_font = Font(name="Segoe UI", size=10, bold=True, color="0B3B8C")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=2, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 24

    ok_fill = PatternFill("solid", fgColor="E7F8EE")
    fail_fill = PatternFill("solid", fgColor="FDECEC")
    warn_fill = PatternFill("solid", fgColor="FFF8E5")

    for r in rows:
        ws.append([
            r.index,
            r.full_name,
            r.phone,
            r.carrier,
            r.msg_status,
            r.label_status,
            r.friend_status,
            r.alias_status,
            r.timestamp,
            r.detail,
        ])
        cur_row = ws.max_row
        status_cell = ws.cell(row=cur_row, column=5)
        low = r.msg_status.lower()
        if "thành công" in low or "giả lập" in low:
            status_cell.fill = ok_fill
        elif "thất bại" in low or "chặn" in low or "lỗi" in low or "chưa đăng ký" in low:
            status_cell.fill = fail_fill
        elif r.msg_status:
            status_cell.fill = warn_fill

        # Force SĐT column as text so Excel keeps leading zero
        phone_cell = ws.cell(row=cur_row, column=3)
        phone_cell.number_format = "@"

    widths = [7, 24, 15, 13, 22, 18, 18, 28, 20, 38]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws.freeze_panes = "A3"

    # Dedicated 2nd sheet for all customers who blocked messages from strangers ('Chặn người lạ')
    blocked_rows = [
        r for r in rows
        if "chặn người lạ" in (r.msg_status or "").lower()
        or "chặn không nhận tin nhắn" in (r.detail or "").lower()
        or "chặn tin nhắn từ người lạ" in (r.detail or "").lower()
        or "không nhận tin nhắn từ người lạ" in (r.detail or "").lower()
    ]
    if blocked_rows:
        ws_blk = wb.create_sheet(title="Chặn người lạ")
        ws_blk.merge_cells("A1:G1")
        ws_blk["A1"] = f"DANH SÁCH KHÁCH CHẶN NGƯỜI LẠ ({len(blocked_rows)} SĐT)"
        ws_blk["A1"].font = Font(name="Segoe UI", size=13, bold=True, color="FFFFFF")
        ws_blk["A1"].fill = PatternFill("solid", fgColor="D92D20")
        ws_blk["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws_blk.row_dimensions[1].height = 28

        b_headers = ["STT", "Tên khách hàng", "SĐT chuẩn VN", "Nhà mạng", "Trạng thái", "Thời gian", "Lý do chi tiết"]
        ws_blk.append(b_headers)
        for col_idx in range(1, len(b_headers) + 1):
            c = ws_blk.cell(row=2, column=col_idx)
            c.fill = PatternFill("solid", fgColor="FEE4E2")
            c.font = Font(name="Segoe UI", size=10, bold=True, color="912018")
            c.alignment = Alignment(horizontal="center", vertical="center")
        ws_blk.row_dimensions[2].height = 24

        for idx, r in enumerate(blocked_rows, start=1):
            ws_blk.append([idx, r.full_name, r.phone, r.carrier, r.msg_status, r.timestamp, r.detail])
            ws_blk.cell(row=ws_blk.max_row, column=3).number_format = "@"

        for i, w in enumerate([7, 26, 16, 14, 26, 20, 44], start=1):
            ws_blk.column_dimensions[get_column_letter(i)].width = w
        ws_blk.freeze_panes = "A3"

    wb.save(dest)
    return dest


def export_blocked_strangers_xlsx(records: Dict[str, dict], out_path: str | Path) -> Path:
    """Export all accumulated 'Chặn người lạ' phone numbers from tool data store into a clean Excel report."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Chặn người lạ"

    ws.merge_cells("A1:H1")
    ws["A1"] = (
        f"DANH SÁCH KHÁCH HÀNG CÓ ZALO NHƯNG CHẶN NGƯỜI LẠ "
        f"({len(records)} SĐT — {datetime.now().strftime('%d/%m/%Y %H:%M')})"
    )
    ws["A1"].font = Font(name="Segoe UI", size=13, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="D92D20")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    headers = [
        "STT", "Tên khách hàng (Data)", "Tên Zalo của khách", "SĐT chuẩn VN",
        "Nhà mạng", "Lý do chặn", "Thời gian phát hiện", "Nguồn file data",
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=2, column=col_idx)
        c.fill = PatternFill("solid", fgColor="FEE4E2")
        c.font = Font(name="Segoe UI", size=10, bold=True, color="912018")
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 24

    items = sorted(records.values(), key=lambda x: str(x.get("timestamp") or ""))
    for idx, entry in enumerate(items, start=1):
        ws.append([
            idx,
            str(entry.get("full_name") or ""),
            str(entry.get("zalo_name") or ""),
            str(entry.get("phone") or ""),
            str(entry.get("carrier") or ""),
            str(entry.get("reason") or "Chặn tin nhắn từ người lạ"),
            str(entry.get("timestamp") or ""),
            str(entry.get("source_name") or ""),
        ])
        ws.cell(row=ws.max_row, column=4).number_format = "@"

    for i, w in enumerate([7, 24, 24, 16, 13, 40, 20, 28], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A3"
    wb.save(dest)
    return dest


def export_remaining_customers_xlsx(
    customers: List[CustomerRecord],
    out_path: str | Path,
    start_row_number: int = 1,
    source_name: str = "",
    result_rows: Optional[List[SendResultRow]] = None,
) -> Path:
    """Export remaining unprocessed customer rows to an Excel file directly re-importable into this tool.

    Row 1 of Sheet 1 contains clean standard headers ('STT', 'Họ tên', 'Xưng hô', 'SĐT', 'Mã căn', ...)
    so re-importing the exported file preserves every customer's Name, Phone, and Unit Code ('Mã căn') losslessly.
    """
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data còn lại chưa chạy"

    headers = [
        "STT", "Họ tên", "Giới tính", "SĐT", "Mã căn",
        "Nhà mạng", "Ghi chú", "Tình trạng SĐT",
    ]
    ws.append(headers)
    header_fill = PatternFill("solid", fgColor="0068FF")
    header_font = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    invalid_fill = PatternFill("solid", fgColor="FEF3F2")
    invalid_font = Font(name="Segoe UI", size=10, color="B42318")

    for offset, c in enumerate(customers):
        stt = max(1, int(start_row_number)) + offset
        phone_val = c.phone or c.raw_phone or ""
        status_val = "Hợp lệ" if c.is_valid else f"Lỗi: {c.parse_note or 'SĐT sai chuẩn'}"
        ws.append([
            stt,
            c.full_name or c.raw_name or "",
            (getattr(c, "gender", "") or c.salutation or ""),
            phone_val,
            c.unit_code or "",
            c.carrier or "",
            c.note or "",
            status_val,
        ])
        cur_row = ws.max_row
        # Force SĐT and Mã căn columns as Text ('@') so Excel never strips leading zeros or converts unit codes to dates/numbers
        ws.cell(row=cur_row, column=4).number_format = "@"
        ws.cell(row=cur_row, column=5).number_format = "@"
        if not c.is_valid:
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=cur_row, column=col_idx)
                cell.fill = invalid_fill
                cell.font = invalid_font

    widths = [8, 26, 11, 16, 18, 13, 28, 22]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:H{max(1, ws.max_row)}"

    # Optional 2nd sheet: include session results if any rows were already processed in this session
    if result_rows:
        ws_res = wb.create_sheet(title="Kết quả phiên chạy")
        r_headers = [
            "STT", "Tên khách hàng", "SĐT chuẩn VN", "Mã căn", "Nhà mạng",
            "Trạng thái gửi tin", "Phân loại Zalo", "Kết bạn",
            "Lưu tên gợi nhớ", "Thời gian", "Ghi chú chi tiết",
        ]
        ws_res.append(r_headers)
        res_fill = PatternFill("solid", fgColor="E8F2FF")
        res_font = Font(name="Segoe UI", size=10, bold=True, color="0B3B8C")
        for col_idx in range(1, len(r_headers) + 1):
            cell = ws_res.cell(row=1, column=col_idx)
            cell.fill = res_fill
            cell.font = res_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws_res.row_dimensions[1].height = 24
        for r in result_rows:
            ws_res.append([
                r.index, r.full_name, r.phone, r.unit_code, r.carrier,
                r.msg_status, r.label_status, r.friend_status,
                r.alias_status, r.timestamp, r.detail,
            ])
            ws_res.cell(row=ws_res.max_row, column=3).number_format = "@"
            ws_res.cell(row=ws_res.max_row, column=4).number_format = "@"
        for i, w in enumerate([7, 24, 15, 16, 13, 22, 18, 18, 28, 20, 38], start=1):
            ws_res.column_dimensions[get_column_letter(i)].width = w
        ws_res.freeze_panes = "A2"

    wb.save(dest)
    return dest


def export_clean_customers_xlsx(
    customers: List[CustomerRecord],
    out_path: str | Path,
    extra_unnamed_phones: Optional[List[Tuple[str, str, str]]] = None,
    rejected_records: Optional[List[CustomerRecord]] = None,
) -> Path:
    """Export normalized, deduplicated, Zalo-ready Vietnamese customers to a clean .xlsx workbook.

    Sheet 1 ('DSKH Chuẩn Zalo') uses exact tool-native headers ('STT', 'Họ tên', 'Giới tính', 'SĐT', 'Mã căn',
    'Nhà mạng', 'Ghi chú') with '@' text formatting on SĐT & Mã căn for 100% lossless import into the tool.
    Optional Sheet 2 ('SĐT bổ sung chưa có tên') and Sheet 3 ('Bị loại - SĐT sai') are auto-skipped on import.
    """
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DSKH Chuẩn Zalo"

    headers = ["STT", "Họ tên", "Giới tính", "SĐT", "Mã căn", "Nhà mạng", "Ghi chú"]
    ws.append(headers)
    header_fill = PatternFill("solid", fgColor="0068FF")
    header_font = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    for idx, c in enumerate(customers, start=1):
        gender_val = (getattr(c, "gender", "") or "").strip()
        if not gender_val:
            if c.salutation == "Anh":
                gender_val = "Nam"
            elif c.salutation == "Chị":
                gender_val = "Nữ"
            else:
                gender_val = c.salutation or "Anh/Chị"
        ws.append([
            idx,
            c.full_name or c.raw_name or "",
            gender_val,
            c.phone or "",
            c.unit_code or "",
            c.carrier or "",
            c.note or "",
        ])
        r_num = ws.max_row
        ws.cell(row=r_num, column=4).number_format = "@"
        ws.cell(row=r_num, column=5).number_format = "@"

    for i, w in enumerate([7, 30, 11, 15, 14, 13, 38], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:G{max(1, ws.max_row)}"

    if extra_unnamed_phones:
        ws_extra = wb.create_sheet(title="SĐT bổ sung chưa có tên")
        e_headers = ["STT", "SĐT", "Nhà mạng", "Nguồn trích xuất"]
        ws_extra.append(e_headers)
        e_fill = PatternFill("solid", fgColor="E8F2FF")
        e_font = Font(name="Segoe UI", size=10, bold=True, color="0B3B8C")
        for col_idx in range(1, len(e_headers) + 1):
            c = ws_extra.cell(row=1, column=col_idx)
            c.fill = e_fill
            c.font = e_font
            c.alignment = Alignment(horizontal="center", vertical="center")
        ws_extra.row_dimensions[1].height = 24
        for idx, (phone, carrier, source_label) in enumerate(extra_unnamed_phones, start=1):
            ws_extra.append([idx, phone, carrier, source_label])
            ws_extra.cell(row=ws_extra.max_row, column=2).number_format = "@"
        for i, w in enumerate([7, 16, 14, 32], start=1):
            ws_extra.column_dimensions[get_column_letter(i)].width = w
        ws_extra.freeze_panes = "A2"

    if rejected_records:
        ws_rej = wb.create_sheet(title="Bị loại - SĐT sai")
        r_headers = ["STT", "Họ tên gốc", "SĐT gốc", "Mã căn", "Ghi chú", "Lý do loại"]
        ws_rej.append(r_headers)
        r_fill = PatternFill("solid", fgColor="FEE4E2")
        r_font = Font(name="Segoe UI", size=10, bold=True, color="912018")
        for col_idx in range(1, len(r_headers) + 1):
            c = ws_rej.cell(row=1, column=col_idx)
            c.fill = r_fill
            c.font = r_font
            c.alignment = Alignment(horizontal="center", vertical="center")
        ws_rej.row_dimensions[1].height = 24
        for idx, rec in enumerate(rejected_records, start=1):
            ws_rej.append([
                idx,
                rec.full_name or rec.raw_name or "",
                rec.raw_phone or rec.phone or "",
                rec.unit_code or "",
                rec.note or "",
                rec.parse_note or "Không phải SĐT di động VN chuẩn 10 số",
            ])
            ws_rej.cell(row=ws_rej.max_row, column=3).number_format = "@"
            ws_rej.cell(row=ws_rej.max_row, column=4).number_format = "@"
        for i, w in enumerate([7, 30, 26, 14, 24, 38], start=1):
            ws_rej.column_dimensions[get_column_letter(i)].width = w
        ws_rej.freeze_panes = "A2"

    wb.save(dest)
    return dest


def export_contacts_vcf(rows: List[SendResultRow], out_path: str | Path, alias_template: str = "{ho_ten} - {sdt}") -> Path:
    """Export successfully messaged customers to standard UTF-8 vCard (.vcf) with Name + Phone."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tpl = (alias_template or "{ho_ten} - {sdt}").strip()
    if "{sdt}" not in tpl:
        tpl = f"{tpl} - {{sdt}}"
    blocks: List[str] = []
    seen_phones = set()
    for r in rows:
        if "thành công" not in r.msg_status.lower() and "giả lập" not in r.msg_status.lower():
            continue
        if not r.phone or r.phone in seen_phones:
            continue
        seen_phones.add(r.phone)
        name = r.full_name.strip() or "Khách hàng"
        fn = render_alias_template(
            template=tpl,
            name_full=name,
            name_first=name.split()[-1] if name else "Khách",
            salutation="",
            phone=r.phone,
            unit_code=r.unit_code or "",
            max_len=80,
        )
        if r.phone not in fn:
            fn = f"{fn} - {r.phone}".strip(" -")
        blocks.append(
            "\n".join([
                "BEGIN:VCARD",
                "VERSION:3.0",
                f"FN:{fn}",
                f"N:;{fn};;;",
                f"TEL;TYPE=CELL:{r.phone}",
                f"NOTE:Zalo Tool - {r.label_status} ({r.timestamp})",
                "END:VCARD",
            ])
        )
    dest.write_text("\n".join(blocks), encoding="utf-8")
    return dest
