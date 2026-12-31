"""Vietnamese phone number, customer name, and spreadsheet/text parser."""

from __future__ import annotations

import csv
import html
from html.parser import HTMLParser
import io
import re
import struct
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import openpyxl

SUPPORTED_DATA_EXTENSIONS = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".txt")

# Official Vietnamese 10-digit mobile prefixes (post-2018 11->10 digit migration)
VN_CARRIER_PREFIXES = {
    # Viettel
    "032": "Viettel", "033": "Viettel", "034": "Viettel", "035": "Viettel",
    "036": "Viettel", "037": "Viettel", "038": "Viettel", "039": "Viettel",
    "086": "Viettel", "096": "Viettel", "097": "Viettel", "098": "Viettel",
    # MobiFone
    "070": "MobiFone", "076": "MobiFone", "077": "MobiFone", "078": "MobiFone",
    "079": "MobiFone", "089": "MobiFone", "090": "MobiFone", "093": "MobiFone",
    # VinaPhone
    "081": "VinaPhone", "082": "VinaPhone", "083": "VinaPhone", "084": "VinaPhone",
    "085": "VinaPhone", "088": "VinaPhone", "091": "VinaPhone", "094": "VinaPhone",
    # Vietnamobile
    "052": "Vietnamobile", "056": "Vietnamobile", "058": "Vietnamobile", "092": "Vietnamobile",
    # Gmobile / Virtual / Wintel / iTelecom / Reddi / Local
    "055": "Wintel", "059": "Gmobile", "087": "iTelecom", "099": "Gmobile",
}

# Legacy 11-digit VN mobile prefix -> modern 10-digit prefix
LEGACY_11_TO_10 = {
    # Viettel
    "0162": "032", "0163": "033", "0164": "034", "0165": "035",
    "0166": "036", "0167": "037", "0168": "038", "0169": "039",
    # MobiFone
    "0120": "070", "0121": "079", "0122": "077", "0126": "076", "0128": "078",
    # VinaPhone
    "0123": "083", "0124": "084", "0125": "085", "0127": "081", "0129": "082",
    # Vietnamobile
    "0186": "056", "0188": "058",
    # Gmobile
    "0199": "059",
}

SALUTATION_MAP = {
    "anh": "Anh",
    "a": "Anh",
    "a.": "Anh",
    "nam": "Anh",
    "male": "Anh",
    "chị": "Chị",
    "chi": "Chị",
    "c": "Chị",
    "c.": "Chị",
    "nữ": "Chị",
    "nu": "Chị",
    "female": "Chị",
    "em": "Em",
    "e": "Em",
    "cô": "Cô",
    "co": "Cô",
    "chú": "Chú",
    "chu": "Chú",
    "bác": "Bác",
    "bac": "Bác",
    "bạn": "Bạn",
    "ban": "Bạn",
    "ông": "Anh",
    "ong": "Anh",
    "bà": "Chị",
    "ba": "Chị",
    "mr": "Anh",
    "mr.": "Anh",
    "ms": "Chị",
    "ms.": "Chị",
    "mrs": "Chị",
    "mrs.": "Chị",
}

PHONE_HEADER_KEYWORDS = (
    "sdt", "sđt", "so dien thoai", "số điện thoại", "dien thoai", "điện thoại",
    "phone", "mobile", "di dong", "di động", "dtdd", "đtdd", "tel", "hotline",
    "so dt", "số đt", "so zalo", "số zalo", "contact", "zalo", "lien he", "liên hệ",
)
_PHONE_HEADER_EXCLUDE_KEYWORDS = (
    "dia chi", "address", "nguoi", "person", "email", "mail",
    "cmnd", "cccd", "passport", "ho chieu", "hop dong", "ngan hang", "stk", "so tai khoan",
)
ZALO_NAME_HEADER_KEYWORDS = (
    "ten zalo", "tên zalo", "zalo name", "nick zalo", "tai khoan zalo", "tài khoản zalo",
)
CONTACT_NAME_HEADER_KEYWORDS = (
    "nguoi lien lac", "người liên lạc", "nguoi lien he", "người liên hệ",
    "nguoi dai dien", "người đại diện", "contact person", "dai dien", "đại diện",
)
NAME_HEADER_KEYWORDS = (
    "ho ten", "họ tên", "ho va ten", "họ và tên", "ten khach", "tên khách",
    "ten kh", "tên kh", "khach hang", "khách hàng",
    "chu ho", "chủ hộ", "chu nha", "chủ nhà", "chu can", "chủ căn",
    "chu so huu", "chủ sở hữu", "nguoi mua", "người mua", "ben mua", "bên mua",
    "ten", "tên", "name", "fullname", "full name",
    "customer", "nguoi nhan", "người nhận",
)
NOTE_HEADER_KEYWORDS = (
    "ghi chu", "ghi chú", "note", "mo ta", "mô tả", "nhom", "nhóm", "san pham", "sản phẩm",
    "toa nha", "tòa nhà", "thap", "tháp", "block", "phan khu", "phân khu", "du an", "dự án",
)
SALUTATION_HEADER_KEYWORDS = ("gioi tinh", "giới tính", "gender", "sex", "danh xung", "danh xưng", "xung ho", "xưng hô")

# Non-customer summary/report/excluded sheet names skipped automatically during multi-sheet Excel imports
_SKIP_SHEET_NAME_KEYWORDS = (
    "ket qua phien chay", "ket qua", "bao cao", "thong ke", "da gui",
    "bi loai", "khong hop le", "so loi", "sdt bo sung", "chan nguoi la",
    "report", "summary", "log",
)

# Explicit 2-digit old VN/foreign landline area code format (e.g. '08 3820 7612', '(08) 3865 5784', '04 864 6886', '03 988 771 49')
_OLD_2DIGIT_AREA_RE = re.compile(r"^\s*(?:\(\s*0[348]\s*\)|0[348][\s.\-]+\d)")

# Street-address / non-phone noise markers preventing accidental phone rescue from address columns
_ADDRESS_LIKE_RE = re.compile(
    r"(?:\bphường\b|\bquận\b|\bđường\b|\btphcm\b|\bhà nội\b|\bthành phố\b|\bchung cư\b"
    r"|\btx\.\b|\btp\.\b|\bkp\d|\btổ\s+\d|\bthôn\b|\bxã\b|\bhuyện\b|\btỉnh\b"
    r"|\busa\b|\bcanada\b|\baustralia\b|\bamerica\b|\bcalifornia\b|\bsingapore\b"
    r"|\bhong\s*kong\b|\bjapan\b|\bkorea\b|\bfrance\b|\bgermany\b|\bswitzerland\b"
    r"|\bstreet\b|\broad\b|\bave\b|\bdr\b|\bcir\b|\bblvd\b|\bapt\b|@)",
    re.IGNORECASE,
)
_COMPANY_WORD_RE = re.compile(
    r"(?:công\s*ty|cong\s*ty|\bcty\b|\btnhh\b|\bmtv\b|cổ\s*phần|co\s*phan|\bcp\b|\bdntn\b"
    r"|doanh\s*nghiệp|tập\s*đoàn|tổng\s*công\s*ty|văn\s*phòng|đại\s*diện|ngân\s*hàng"
    r"|\bcorporation\b|\bcorp\.?\b|\bltd\.?\b|\bllc\b|\bjsc\b)",
    re.IGNORECASE,
)
_NON_SALUTATION_GENDER_VALS = {"công ty", "cong ty", "dntn", "văn phòng", "van phong", "vk", "company", "org"}

# Vietnamese legacy font conversion tables (TCVN3/ABC & VNI-Windows -> Unicode NFC)
_TCVN3_CHAR_MAP = {
    "\u00b8": "á", "\u00b5": "à", "\u00b6": "ả", "\u00b7": "ã", "\u00b9": "ạ",
    "\u00a8": "ă", "\u00be": "ắ", "\u00bb": "ằ", "\u00bc": "ẳ", "\u00bd": "ẵ", "\u00c6": "ặ",
    "\u00a9": "â", "\u00ca": "ấ", "\u00c7": "ầ", "\u00c8": "ẩ", "\u00c9": "ẫ", "\u00cb": "ậ",
    "\u00ae": "đ", "\u00a7": "Đ",
    "\u00d0": "é", "\u00cc": "è", "\u00ce": "ẻ", "\u00cf": "ẽ", "\u00d1": "ẹ",
    "\u00aa": "ê", "\u00d5": "ế", "\u00d2": "ề", "\u00d3": "ể", "\u00d4": "ễ", "\u00d6": "ệ",
    "\u00dd": "í", "\u00d7": "ì", "\u00d8": "ỉ", "\u00dc": "ĩ", "\u00de": "ị",
    "\u00e3": "ó", "\u00df": "ò", "\u00e1": "ỏ", "\u00e2": "õ", "\u00e4": "ọ",
    "\u00ab": "ô", "\u00e8": "ố", "\u00e5": "ồ", "\u00e6": "ổ", "\u00e7": "ỗ", "\u00e9": "ộ",
    "\u00ac": "ơ", "\u00ed": "ớ", "\u00ea": "ờ", "\u00eb": "ở", "\u00ec": "ỡ", "\u00ee": "ợ",
    "\u00f3": "ú", "\u00ef": "ù", "\u00f1": "ủ", "\u00f2": "ũ", "\u00f4": "ụ",
    "\u00ad": "ư", "\u00f8": "ứ", "\u00f5": "ừ", "\u00f6": "ử", "\u00f7": "ữ", "\u00f9": "ự",
    "\u00fd": "ý", "\u00fa": "ỳ", "\u00fb": "ỷ", "\u00fc": "ỹ", "\u00fe": "ỵ",
    "\u00a1": "Ă", "\u00a2": "Â", "\u00a3": "Ê", "\u00a4": "Ô", "\u00a5": "Ơ", "\u00a6": "Ư",
    # Windows-1252 control-range aliases when TCVN3 bytes 0x80-0x9F were decoded as CP1252
    "\u2020": "á", "\u2021": "ầ", "\u02c6": "ẩ", "\u2030": "ẫ", "\u0160": "ấ",
    "\u201e": "ạ", "\u0152": "ă", "\u2022": "à", "\u2013": "ả", "\u2014": "ã",
}
_TCVN3_TRANSLATE = str.maketrans(_TCVN3_CHAR_MAP)
# Characters that NEVER appear inside valid Unicode Vietnamese words (unambiguous TCVN3 signature!)
_TCVN3_EXCLUSIVE_CHARS = (
    "\u00a1\u00a2\u00a3\u00a4\u00a5\u00a6\u00a7\u00a8\u00a9\u00aa\u00ab\u00ac\u00ad\u00ae"
    "\u00b5\u00b6\u00b7\u00b8\u00b9\u00bb\u00bc\u00bd\u00be\u00c6\u00c7\u00cb\u00d1\u00d2\u00d5\u00d6"
    "\u00d7\u00d8\u00dc\u00de\u00df\u00e4\u00e5\u00e6\u00e7\u00eb\u00ee\u00ef\u00f1\u00f6\u00f7\u00f8\u00fc\u00fe"
    "\u2020\u2021\u02c6\u2030\u0160\u201e\u0152"
)
# Also catch uppercase Latin-1 vowel/consonant immediately following a lowercase ASCII letter (e.g. NguyÔn, TrÇn, ThÞ, H×nh)
_TCVN3_STRONG_RE = re.compile(
    rf"(?:[A-Za-z][{re.escape(_TCVN3_EXCLUSIVE_CHARS)}]"
    rf"|[{re.escape(_TCVN3_EXCLUSIVE_CHARS)}][A-Za-z]"
    r"|[a-z][\u00c8\u00c9\u00ca\u00cc\u00ce\u00cf\u00d0\u00d3\u00d4\u00dd])"
)
_VNI_TWO_CHAR_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("aù", "á"), ("aø", "à"), ("aû", "ả"), ("aõ", "ã"), ("aï", "ạ"),
    ("aê", "ă"), ("aé", "ắ"), ("aè", "ằ"), ("aú", "ẳ"), ("aü", "ẵ"), ("aë", "ặ"),
    ("aâ", "â"), ("aá", "ấ"), ("aà", "ầ"), ("aå", "ẩ"), ("aã", "ẫ"), ("aä", "ậ"),
    ("eù", "é"), ("eø", "è"), ("eû", "ẻ"), ("eõ", "ẽ"), ("eï", "ẹ"),
    ("eâ", "ê"), ("eá", "ế"), ("eà", "ề"), ("eå", "ể"), ("eã", "ễ"), ("eä", "ệ"),
    ("où", "ó"), ("oø", "ò"), ("oû", "ỏ"), ("oõ", "õ"), ("oï", "ọ"),
    ("oâ", "ô"), ("oá", "ố"), ("oà", "ồ"), ("oå", "ổ"), ("oã", "ỗ"), ("oä", "ộ"),
    ("ôù", "ớ"), ("ôø", "ờ"), ("ôû", "ở"), ("ôõ", "ỡ"), ("ôï", "ợ"),
    ("uù", "ú"), ("uø", "ù"), ("uû", "ủ"), ("uõ", "ũ"), ("uï", "ụ"),
    ("öù", "ứ"), ("öø", "ừ"), ("öû", "ử"), ("öõ", "ữ"), ("öï", "ự"),
    ("yù", "ý"), ("yø", "ỳ"), ("yû", "ỷ"), ("yõ", "ỹ"),
    ("AÙ", "Á"), ("AØ", "À"), ("AÛ", "Ả"), ("AÕ", "Ã"), ("AÏ", "Ạ"),
    ("AÊ", "Ă"), ("AÉ", "Ắ"), ("AÈ", "Ằ"), ("AÚ", "Ẳ"), ("AÜ", "Ẵ"), ("AË", "Ặ"),
    ("AÂ", "Â"), ("AÁ", "Ấ"), ("AÀ", "Ầ"), ("AÅ", "Ẩ"), ("AÃ", "Ẫ"), ("AÄ", "Ậ"),
    ("EÙ", "É"), ("EØ", "È"), ("EÛ", "Ẻ"), ("EÕ", "Ẽ"), ("EÏ", "Ẹ"),
    ("EÂ", "Ê"), ("EÁ", "Ế"), ("EÀ", "Ề"), ("EÅ", "Ể"), ("EÃ", "Ễ"), ("EÄ", "Ệ"),
    ("OÙ", "Ó"), ("OØ", "Ò"), ("OÛ", "Ỏ"), ("OÕ", "Õ"), ("OÏ", "Ọ"),
    ("OÂ", "Ô"), ("OÁ", "Ố"), ("OÀ", "Ồ"), ("OÅ", "Ổ"), ("OÃ", "Ỗ"), ("OÄ", "Ộ"),
    ("ÔÙ", "Ớ"), ("ÔØ", "Ờ"), ("ÔÛ", "Ở"), ("ÔÕ", "Ỡ"), ("ÔÏ", "Ợ"),
    ("UÙ", "Ú"), ("UØ", "Ù"), ("UÛ", "Ủ"), ("UÕ", "Ũ"), ("UÏ", "Ụ"),
    ("ÖÙ", "Ứ"), ("ÖØ", "Ừ"), ("ÖÛ", "Ử"), ("ÖÕ", "Ữ"), ("ÖÏ", "Ự"),
    ("YÙ", "Ý"), ("YØ", "Ỳ"), ("YÛ", "Ỷ"), ("YÕ", "Ỹ"),
)
_VNI_ONE_CHAR_MAP = str.maketrans({
    "ô": "ơ", "Ô": "Ơ", "ö": "ư", "Ö": "Ư", "ñ": "đ", "Ñ": "Đ",
    "ò": "ị", "Ò": "Ị", "æ": "ỉ", "Æ": "Ỉ", "ó": "ĩ", "Ó": "Ĩ", "î": "ỵ", "Î": "Ỵ",
})
# Unambiguous VNI-Windows sequences ONLY (never matches valid Unicode diphthongs like 'oá'/'oà'/'oã' in 'Hóa'/'Hoàng'/'Doãn'!)
_VNI_STRONG_RE = re.compile(
    r"(?:[A-Za-z][øûïüëåäöñæîØÛÏÜËÅÄÖÑÆÎ]|[øûïüëåäöñæîØÛÏÜËÅÄÖÑÆÎ][A-Za-z]"
    r"|[aA][ùõêéèúâáàãÙÕÊÉÈÚÂÁÀÃ]"
    r"|[eE][ùõâáàãÙÕÂÁÀÃ]"
    r"|[oO][ùõâÙÕÂ]"
    r"|[uUyY][ùõÙÕ]"
    r"|[ôÔ][ùøûõïÙØÛÕÏ])"
)
_CP1252_CONT = r"\x80-\xbf\u20ac\u201a\u0192\u201e\u2026\u2020\u2021\u02c6\u2030\u0160\u2039\u0152\u017d\u2018\u2019\u201c\u201d\u2022\u2013\u2014\u02dc\u2122\u0161\u203a\u0153\u017e\u0178"
_UTF8_MOJIBAKE_RE = re.compile(rf"(?:[ÃÄÆ][{_CP1252_CONT}]|á[»º][{_CP1252_CONT}]|â€[“”‘’–—])")
_VN_UNICODE_EXCLUSIVE_RE = re.compile(r"[ăđơưũĩĂĐƠƯŨĨạ-ỹẠ-Ỹ]")
_VN_ANY_DIACRITIC_RE = re.compile(r"[àáâãèéêìíòóôõùúýăđơưũĩạ-ỹÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚÝĂĐƠƯŨĨẠ-Ỹ]")

# Vietnamese gender inference dictionaries (used for Excel/data rows; live Zalo profile gender overrides when available)
_COMPANY_NAME_MARKERS = (
    "công ty", "cong ty", "cty", "tnhh", "mtv", "cổ phần", "co phan", "doanh nghiệp",
    "tập đoàn", "ngân hàng", "bệnh viện", "phòng khám", "nhà hàng", "khách sạn",
    "trung tâm", "cửa hàng", "shop ", "store ", "salon ", "spa ", "bđs ", "land ", "group ",
)
_PRESERVE_ACRONYMS = {"TNHH", "MTV", "CP", "BĐS", "VN", "VIP", "TM", "DV", "XD", "SX", "XNK", "QL", "TP", "HCM", "HN"}
_COMPOUND_FEMALE_NAMES = {
    "anh thư", "mai khanh", "phương anh", "minh anh", "ngọc anh", "lan anh", "vân anh",
    "mai anh", "quỳnh anh", "trâm anh", "thùy anh", "tú anh", "hồng anh", "kim anh",
    "nguyệt anh", "kỳ anh", "diệu anh", "khánh linh", "phương linh", "thùy linh", "mỹ linh",
    "ngọc linh", "gia linh", "bảo linh", "yến nhi", "bảo ngọc", "minh ngọc", "hồng ngọc",
    "khánh ngọc", "bích ngọc", "thanh thảo", "phương thảo", "thu thảo", "minh thư", "anh đào",
    "thanh trúc", "thanh tuyền", "mỹ duyên", "kỳ duyên", "thanh hằng", "minh hằng",
    "thúy hằng", "thu hà", "thanh hà", "ngọc hà", "ngọc hân", "gia hân", "bảo hân",
    "tường vy", "thảo vy", "khánh vy", "hải yến", "hoàng yến", "kim yến", "bảo trâm",
    "ngọc trâm", "huyền trang", "thu trang", "thùy trang", "minh trang", "kiều trang",
    "phương uyên", "tố uyên", "nhã uyên", "khánh vân", "thanh vân", "thảo vân", "hồng vân",
}
_COMPOUND_MALE_NAMES = {
    "tuấn anh", "đức anh", "quốc anh", "việt anh", "dũng anh", "hùng anh", "công anh",
    "thế anh", "duy anh", "hoàng anh", "nam anh", "nhật anh", "tiến anh", "mạnh anh",
    "gia huy", "quang huy", "minh quân", "anh quân", "minh khôi", "đăng khôi",
    "minh đức", "anh đức", "minh tuấn", "anh tuấn", "minh quang", "minh triết",
    "minh hoàng", "minh nhật", "minh hiếu", "minh hưng", "minh khang", "gia khang",
    "bảo khang", "đức mạnh", "hữu nghĩa", "trọng nghĩa", "công trường", "quốc bảo",
    "gia bảo", "thành đạt", "tiến đạt", "tấn phát", "hồng phát", "minh trí", "đức trí",
    "hoàng nam", "hải nam", "thành nam", "quang vinh", "thành công", "quốc cường",
    "mạnh cường", "đức dũng", "tiến dũng", "mạnh hùng", "quốc hùng", "đức thịnh",
}
_FEMALE_MIDDLE_NAMES = {
    "thị", "mỹ", "bích", "diễm", "khuê", "kiều", "lệ", "quỳnh", "tuyết", "yến",
    "thúy", "thùy", "thu", "mai", "diệu", "cẩm", "như", "tố", "nhã", "tường", "huyền", "phương",
}
_MALE_MIDDLE_NAMES = {
    "văn", "đức", "công", "hữu", "mạnh", "quốc", "trọng", "đình", "tấn", "bá",
    "đăng", "khắc", "tiến", "thế", "quang", "viết", "sỹ", "sĩ", "đắc", "huy", "duy", "chí",
}
_FEMALE_GIVEN_NAMES = {
    "thư", "hương", "lan", "trang", "thảo", "huyền", "nga", "mai", "trinh", "nhung",
    "yến", "nhi", "hạnh", "hoa", "ngân", "oanh", "phượng", "tuyền", "tuyết", "uyên",
    "vy", "diệp", "loan", "ly", "trâm", "tiên", "hằng", "huệ", "liên", "my", "nguyệt",
    "nhài", "quỳnh", "sương", "thắm", "thoa", "thủy", "thúy", "thùy", "trà", "vân",
    "cúc", "đào", "dung", "ngà", "nhàn", "nương", "quyên", "thơ", "thơm", "tươi",
    "xinh", "hân", "ngọc", "khuê", "kiều", "duyên", "hồng", "lệ", "nhụy", "phụng",
    "trúc", "xuân", "hiền", "nhã", "tuyết", "nghi", "diễm", "mỹ", "bích", "cẩm", "như",
}
_MALE_GIVEN_NAMES = {
    "trường", "hùng", "dũng", "cường", "tuấn", "nam", "long", "phong", "phúc", "quân",
    "sơn", "thắng", "thịnh", "toàn", "trung", "tùng", "việt", "vinh", "vũ", "khải",
    "khang", "khoa", "kiên", "lâm", "lộc", "nghĩa", "nhân", "phát", "tài", "thái",
    "triết", "trí", "bách", "chiến", "chương", "đạt", "đông", "hào", "hiệp", "hiếu",
    "hưng", "huy", "kiệt", "lợi", "luân", "mạnh", "nghiêm", "phi", "quảng", "quốc",
    "sinh", "sỹ", "sĩ", "tân", "thành", "thiên", "thiệu", "thuấn", "tiến", "tín",
    "tỉnh", "trọng", "trực", "tuân", "tuyến", "tuyển", "vương", "hải", "hoàng", "đức",
    "công", "hữu", "bình", "định", "giáp", "khôi", "kỳ", "lực", "nguyên", "quang",
    "quyết", "sáng", "thiện", "thông", "thuần", "tiệp", "toản", "tới", "triệu", "trình",
    "tuyên", "vĩ", "vĩnh", "vượng", "dương", "tùng", "bảo", "đăng", "duy", "văn", "tấn",
}
UNIT_CODE_HEADER_EXACT = (
    "can", "căn", "unit", "apt", "ma", "mã", "sp", "lo", "lô", "can/lo", "căn/lô", "ma can/lo", "mã căn/lô",
)
UNIT_CODE_HEADER_KEYWORDS = (
    "ma can", "mã căn", "ma can ho", "mã căn hộ",
    "ma san pham", "mã sản phẩm", "ma sp", "mã sp", "masp", "macan",
    "so can", "số căn", "so can ho", "số căn hộ", "can ho", "căn hộ",
    "ma lo", "mã lô", "so lo", "số lô", "ma nen", "mã nền",
    "ma nha", "mã nhà", "ma biet thu", "mã biệt thự", "ma bds", "mã bđs",
    "ky hieu can", "ký hiệu căn", "ma so can", "mã số căn",
    "unit code", "unit_code", "unit no", "product code", "product_code", "apartment",
)

VN_PHONE_INLINE_RE = re.compile(
    r"(?<!\d)(?:\+?84|0084|0)?[\s.\-()]*([1-9](?:[\s.\-()]*\d){7,10})(?!\d)"
)
UNIT_CODE_VALUE_RE = re.compile(
    r"^(?=[A-Za-z0-9.\-_/ ]{2,24}$)(?=.*\d)(?:[A-Za-z]{1,6}[0-9A-Za-z.\-_/]{1,20}|[0-9]{1,3}[A-Za-z][0-9A-Za-z.\-_/]{0,18}|[0-9]{1,3}[.\-/][0-9A-Za-z]{1,6}(?:[.\-/][0-9A-Za-z]{1,6})?)$"
)
DATE_LIKE_RE = re.compile(r"^(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})$")


@dataclass
class ParsedPhone:
    raw: str
    normalized: str
    is_valid: bool
    carrier: str = ""
    note: str = ""


@dataclass
class CustomerRecord:
    raw_name: str
    raw_phone: str
    phone: str
    full_name: str
    first_name: str
    salutation: str = "Anh/Chị"
    gender: str = ""  # "Nam" | "Nữ" | ""
    zalo_name: str = ""  # Real Zalo display name (from Excel 'Tên Zalo' or live Zalo profile)
    carrier: str = ""
    unit_code: str = ""
    note: str = ""
    is_valid: bool = True
    parse_note: str = ""
    extra: dict = field(default_factory=dict)

    def format_alias(self, template: str = "{ten_zalo} - {sdt}", max_len: int = 40) -> str:
        """Format contact alias in exact token order (e.g. 'Tên Zalo - SĐT - Mã căn') within Zalo's length cap."""
        base_name = (self.zalo_name or "").strip() or (self.full_name or "").strip() or "Khách hàng"
        return render_alias_template(
            template=template,
            name_full=base_name,
            name_first=self.first_name or base_name,
            salutation=self.salutation or "Anh/Chị",
            phone=self.phone,
            unit_code=self.unit_code,
            note=self.note,
            max_len=max_len,
        )

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CustomerRecord":
        valid = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        rec = cls(**valid)
        if not rec.gender:
            rec.gender = salutation_to_gender(rec.salutation) or infer_vn_gender_from_name(rec.full_name or rec.zalo_name)
            if rec.gender and rec.salutation in ("", "Anh/Chị"):
                rec.salutation = gender_to_salutation(rec.gender)
        return rec


def fix_vietnamese_encoding(text: str) -> str:
    """Repair common Vietnamese font/encoding corruption (UTF-8 mojibake, TCVN3/ABC, VNI-Windows, NFD -> NFC).

    Never alters already-valid Unicode Vietnamese text!
    """
    if not text:
        return ""
    s = str(text)
    if "&" in s and ";" in s:
        s = html.unescape(s)

    # 1) Repair UTF-8 bytes accidentally decoded as Windows-1252 / Latin-1 (e.g. 'Nguyá»…n VÄƒn An')
    if _UTF8_MOJIBAKE_RE.search(s):
        for enc in ("cp1252", "latin1"):
            try:
                fixed = s.encode(enc).decode("utf-8")
                if fixed and fixed != s and _VN_UNICODE_EXCLUSIVE_RE.search(fixed):
                    s = fixed
                    break
            except Exception:
                continue

    # 2) If text does NOT already contain standard Vietnamese Unicode letters, detect TCVN3 or VNI-Windows
    if not _VN_UNICODE_EXCLUSIVE_RE.search(s):
        converted = False
        has_vni_marker = (
            any(src in s for src, _ in _VNI_TWO_CHAR_PAIRS)
            or any(m in s for m in ("öô", "ÖÔ", "öÔ", "Öô", "ñ", "Ñ"))
        )
        if _TCVN3_STRONG_RE.search(s) and not has_vni_marker:
            cand = s.translate(_TCVN3_TRANSLATE)
            if cand != s and _VN_ANY_DIACRITIC_RE.search(cand):
                s = cand
                converted = True
        if not converted and _VNI_STRONG_RE.search(s):
            cand = s
            for src, dst in _VNI_TWO_CHAR_PAIRS:
                if src in cand:
                    cand = cand.replace(src, dst)
            cand = cand.translate(_VNI_ONE_CHAR_MAP)
            if cand != s and _VN_ANY_DIACRITIC_RE.search(cand):
                s = cand
                converted = True
        if not converted and _TCVN3_STRONG_RE.search(s):
            cand = s.translate(_TCVN3_TRANSLATE)
            if cand != s and _VN_ANY_DIACRITIC_RE.search(cand):
                s = cand

    return unicodedata.normalize("NFC", s)


def gender_to_salutation(gender: str, default_salutation: str = "Anh/Chị") -> str:
    g = _strip_accents_lower(_clean_text(gender))
    if g in ("nam", "male", "m", "anh", "ong", "mr"):
        return "Anh"
    if g in ("nu", "female", "f", "chi", "ba", "ms", "mrs"):
        return "Chị"
    return default_salutation


def salutation_to_gender(salutation: str) -> str:
    s = _strip_accents_lower(_clean_text(salutation))
    if s in ("nam", "male", "m", "anh", "ong", "chu", "mr", "mr."):
        return "Nam"
    if s in ("nu", "female", "f", "chi", "ba", "co", "ms", "ms.", "mrs", "mrs."):
        return "Nữ"
    return ""


def format_gender_display(gender: str, salutation: str = "Anh/Chị") -> str:
    """Compact human-readable Vietnamese label for the 'Giới tính' table column."""
    g = gender or salutation_to_gender(salutation)
    sal = (salutation or "").strip() or gender_to_salutation(g)
    if g == "Nam":
        return f"Nam ({sal})" if sal not in ("Nam", "Anh/Chị") else "Nam (Anh)"
    if g == "Nữ":
        return f"Nữ ({sal})" if sal not in ("Nữ", "Anh/Chị") else "Nữ (Chị)"
    return sal or "Anh/Chị"


def infer_vn_gender_from_name(full_name: str) -> str:
    """Infer Vietnamese gender ('Nam', 'Nữ', or '') accurately from full name (skipping companies)."""
    clean = _clean_text(full_name)
    if not clean:
        return ""
    low = clean.lower()
    if any(mk in low for mk in _COMPANY_NAME_MARKERS):
        return ""

    words = [w.strip(".,;:()[]{}-_/'\"") for w in low.split()]
    words = [w for w in words if w and any(ch.isalpha() for ch in w)]
    if not words:
        return ""

    # 1) Explicit prefix like 'Anh Minh', 'Chị Hoa', 'Ông Hùng', 'Cô Lan'
    if words[0] in ("anh", "ông", "chú", "mr"):
        return "Nam"
    if words[0] in ("chị", "cô", "bà", "ms", "mrs"):
        return "Nữ"

    # 2) Strong compound last-2-word Vietnamese names (e.g. 'Anh Thư', 'Mai Khanh', 'Công Trường', 'Tuấn Anh')
    if len(words) >= 2:
        last_two = f"{words[-2]} {words[-1]}"
        if last_two in _COMPOUND_FEMALE_NAMES:
            return "Nữ"
        if last_two in _COMPOUND_MALE_NAMES:
            return "Nam"

    # 3) Explicit 'Thị' middle name (nearly 100% female in Vietnamese)
    middle_words = words[1:-1] if len(words) >= 3 else (words[:-1] if len(words) == 2 else [])
    if "thị" in middle_words:
        return "Nữ"
    if "văn" in middle_words and words[-1] not in _FEMALE_GIVEN_NAMES:
        return "Nam"

    # 4) Strong given name (last word)
    given = words[-1]
    in_fem_given = given in _FEMALE_GIVEN_NAMES
    in_male_given = given in _MALE_GIVEN_NAMES
    if in_fem_given and not in_male_given:
        return "Nữ"
    if in_male_given and not in_fem_given:
        return "Nam"

    # 5) Strong middle name when given name is ambiguous (e.g. 'Khanh', 'Anh', 'Minh', 'Hà', 'Thanh')
    fem_mid = any(m in _FEMALE_MIDDLE_NAMES for m in middle_words)
    male_mid = any(m in _MALE_MIDDLE_NAMES for m in middle_words)
    if fem_mid and not male_mid:
        return "Nữ"
    if male_mid and not fem_mid:
        return "Nam"

    return ""


def _clean_text(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return ""
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.0f}" if val > 1e6 else str(val)
    s = fix_vietnamese_encoding(str(val))
    # Strip control chars (which break Excel XML) and zero-width / invisible chars
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\ufeff\xa0]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _is_company_name(text: str) -> bool:
    clean = _clean_text(text)
    if not clean:
        return False
    low = clean.lower()
    return any(mk in low for mk in _COMPANY_NAME_MARKERS) or bool(_COMPANY_WORD_RE.search(clean))


def clean_alias_separators(text: str) -> str:
    """Collapse dangling separators/empty brackets when optional tokens like {ma_can} are empty,
    while preserving internal hyphens/dots/slashes inside unit codes (e.g. A1-102.5, B1/08-04)."""
    s = re.sub(r"\(\s*\)|\[\s*\]", "", text or "")
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"(?:^|\s)([-–—|•/])\s+[-–—|•/](?:\s|$)", r" \1 ", s)
    s = re.sub(r"^\s*[-–—|•,/]+\s*", "", s)
    s = re.sub(r"\s*[-–—|•,/]+\s*$", "", s)
    return re.sub(r"\s+", " ", s).strip()


def render_alias_template(
    template: str,
    name_full: str,
    name_first: str = "",
    salutation: str = "Anh/Chị",
    phone: str = "",
    unit_code: str = "",
    note: str = "",
    max_len: int = 40,
) -> str:
    """Render contact alias in exact token order, preserving 100% of SĐT and Mã căn when trimming long names."""
    tpl = (template or "{ten_zalo} - {sdt}").strip() or "{ten_zalo} - {sdt}"
    full_val = (name_full or "").strip() or "Khách hàng"
    first_val = (name_first or "").strip() or (full_val.split()[-1] if full_val.split() else full_val)
    phone_val = (phone or "").strip()
    unit_val = _clean_unit_code(unit_code)
    sal_val = (salutation or "").strip() or "Anh/Chị"
    note_val = (note or "").strip()

    def _apply(n_full: str, n_first: str) -> str:
        raw = (
            tpl.replace("{ten_zalo}", n_full)
            .replace("{ho_ten}", n_full)
            .replace("{ten}", n_first)
            .replace("{danh_xung}", sal_val)
            .replace("{gioi_tinh}", sal_val)
            .replace("{sdt}", phone_val)
            .replace("{ma_can}", unit_val)
            .replace("{ghi_chu}", note_val)
        )
        return clean_alias_separators(raw)

    rendered = _apply(full_val, first_val)
    if max_len <= 0 or len(rendered) <= max_len:
        return rendered

    # Preserve exact token order + full SĐT + full Mã căn; trim ONLY the long name to fit max_len!
    has_name_tok = any(tok in tpl for tok in ("{ten_zalo}", "{ho_ten}", "{ten}"))
    if has_name_tok:
        probe = _apply("X", "X")
        overhead = len(probe) - 1
        budget = max_len - overhead
        if budget >= 2:
            short_full = full_val[:budget].rstrip(" -.,")
            short_first = first_val[:budget].rstrip(" -.,")
            candidate = _apply(short_full, short_first)
            while len(candidate) > max_len and budget > 1:
                budget -= 1
                short_full = full_val[:budget].rstrip(" -.,")
                short_first = first_val[:budget].rstrip(" -.,")
                candidate = _apply(short_full, short_first)
            if len(candidate) <= max_len:
                return candidate

    return clean_alias_separators(rendered[:max_len])


def _clean_unit_code(val: object) -> str:
    """Clean unit/product code ('Mã căn') while preserving EXACT original case, symbols, and leading zeros."""
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return str(val)
    s = unicodedata.normalize("NFC", str(val))
    s = re.sub(r"[\u200b-\u200f\ufeff\xa0]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _looks_like_unit_code(val: str) -> bool:
    """Heuristic for headerless/ambiguous real-estate unit codes (e.g. S1.02-12A05, B1-05.08, NP-12, SH05)."""
    s = _clean_unit_code(val)
    if not s or len(s) < 2 or len(s) > 24:
        return False
    if DATE_LIKE_RE.match(s):
        return False
    if normalize_vn_phone(s).is_valid:
        return False
    # Reject values with >= 3 space-separated words (likely address or description)
    if len(s.split()) > 2:
        return False
    compact = s.replace(" ", "")
    return bool(UNIT_CODE_VALUE_RE.match(compact))


def _strip_accents_lower(text: str) -> str:
    s = text.lower().replace("đ", "d")
    s = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def normalize_vn_phone(raw_value: object, convert_legacy_11: bool = True) -> ParsedPhone:
    """Normalize any Vietnamese phone format into 0xxxxxxxxx standard."""
    raw = _clean_text(raw_value)
    if not raw:
        return ParsedPhone(raw=raw, normalized="", is_valid=False, note="Trống SĐT")

    # Strip leading Excel text-quote apostrophe and inline phone labels (e.g. 'ĐT: 0912.345.678', 'Zalo: 0903123456')
    raw_clean = raw.lstrip("'’` ").strip()
    raw_clean = re.sub(
        r"^(?:sđt|sdt|đtdd|dtdd|đt|dt|tel|phone|mobile|cell|hp|zalo|lh|liên\s*hệ|hotline)\s*[:.\-]?\s*",
        "",
        raw_clean,
        flags=re.IGNORECASE,
    ).strip()

    # Handle scientific notation strings from CSV/Excel exports (e.g. '9.12345678E+08')
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?[eE][+-]?\d+", raw_clean):
        try:
            sci_val = float(raw_clean.replace(",", "."))
            if 1e7 <= sci_val < 1e14:
                raw_clean = f"{sci_val:.0f}"
        except Exception:
            pass

    # Reject explicit 2-digit old landline / foreign area-code format (e.g. '08 3820 7612', '(08) 3865 5784', '03 988 771 49')
    if _OLD_2DIGIT_AREA_RE.match(raw_clean):
        digits_only = re.sub(r"\D", "", raw_clean)
        return ParsedPhone(
            raw=raw,
            normalized=digits_only,
            is_valid=False,
            carrier="",
            note="Số máy bàn cũ / mã vùng 2 số (08/04/03)",
        )

    # Strip trailing parenthetical text notes containing letters (e.g. '0903 602 480 (anh Tài)')
    raw_stripped = re.sub(r"\([^)]*[A-Za-zÀ-ỹ][^)]*\)", " ", raw_clean).strip()
    digits = re.sub(r"\D", "", raw_stripped)
    if not digits:
        return ParsedPhone(raw=raw, normalized="", is_valid=False, note="Không chứa chữ số")

    # Convert country code prefixes: 00840..., 0084..., 840..., 84...
    if digits.startswith("00840") and len(digits) >= 13:
        digits = "0" + digits[5:]
    elif digits.startswith("0084") and len(digits) >= 12:
        digits = "0" + digits[4:]
    elif digits.startswith("840") and len(digits) in (11, 12, 13):
        digits = "0" + digits[3:]
    elif digits.startswith("84") and len(digits) in (10, 11, 12):
        digits = "0" + digits[2:]
    elif not digits.startswith("0"):
        # Excel often strips leading zero: 912345678 (9 digits) or 2438123456 (10 digits landline)
        if len(digits) in (9, 10):
            digits = "0" + digits

    notes: List[str] = []
    if convert_legacy_11 and len(digits) == 11 and digits[:4] in LEGACY_11_TO_10:
        old_prefix = digits[:4]
        digits = LEGACY_11_TO_10[old_prefix] + digits[4:]
        notes.append(f"Chuyển đầu số 11->10 ({old_prefix})")

    # Validate 10-digit mobile
    if len(digits) == 10 and digits[:3] in VN_CARRIER_PREFIXES:
        carrier = VN_CARRIER_PREFIXES[digits[:3]]
        return ParsedPhone(
            raw=raw,
            normalized=digits,
            is_valid=True,
            carrier=carrier,
            note="; ".join(notes),
        )

    # Validate 11-digit VN landline (02x...)
    if len(digits) == 11 and digits.startswith("02"):
        return ParsedPhone(
            raw=raw,
            normalized=digits,
            is_valid=True,
            carrier="Cố định VN",
            note="; ".join(notes),
        )

    # Reject obviously wrong lengths
    return ParsedPhone(
        raw=raw,
        normalized=digits,
        is_valid=False,
        carrier="",
        note=f"SĐT chưa đúng chuẩn VN ({len(digits)} số)",
    )


def score_vn_phone(parsed: ParsedPhone) -> int:
    """Rank Vietnamese phone candidates so Zalo-compatible 10-digit VN mobile numbers always win."""
    if not parsed.is_valid or not parsed.normalized:
        return -1000
    score = 0
    num = parsed.normalized
    # 10-digit Vietnamese mobile number (Zalo requires mobile numbers, NOT landlines!)
    if len(num) == 10 and num[:3] in VN_CARRIER_PREFIXES:
        score += 100
        if parsed.carrier in ("Viettel", "MobiFone", "VinaPhone"):
            score += 20
        elif parsed.carrier in ("Vietnamobile", "Wintel", "iTelecom", "Gmobile"):
            score += 12
    elif len(num) == 11 and num.startswith("02"):
        score += 20  # VN landline — only chosen if no mobile exists
    raw_digits = re.sub(r"\D", "", parsed.raw or "")
    if raw_digits.startswith(("0", "84")):
        score += 10
    if "Chuyển đầu số 11->10" not in (parsed.note or ""):
        score += 5
    return score


def pick_best_vn_phone(candidates: List[ParsedPhone]) -> Optional[ParsedPhone]:
    """Select the single most accurate Vietnamese phone number (10-digit VN mobile prioritized over landline)."""
    valid = [p for p in candidates if p is not None and p.is_valid]
    if not valid:
        return None
    # Preserve original left-to-right order on tie so primary mobile number is kept first
    return max(enumerate(valid), key=lambda pair: (score_vn_phone(pair[1]), -pair[0]))[1]


def extract_vn_phones(raw_value: object, convert_legacy_11: bool = True) -> List[ParsedPhone]:
    """Extract one or more valid VN phone numbers from a cell (e.g. '0912345678, 0987654321')."""
    raw = _clean_text(raw_value)
    if not raw:
        return []

    single = normalize_vn_phone(raw, convert_legacy_11=convert_legacy_11)
    if single.is_valid:
        return [single]

    found: List[ParsedPhone] = []
    seen = set()

    # Split multi-number cells delimited by comma, semicolon, slash, pipe, newline, or spaced dash
    chunks = re.split(r"[,;/|\n]+|\s+[-–—]\s+", raw)
    if len(chunks) > 1:
        for ch in chunks:
            p = normalize_vn_phone(ch, convert_legacy_11=convert_legacy_11)
            if p.is_valid and p.normalized not in seen:
                seen.add(p.normalized)
                found.append(p)
        if found:
            return found

    # Regex fallback for inline embedded phone numbers
    for m in VN_PHONE_INLINE_RE.finditer(raw):
        p = normalize_vn_phone(m.group(0), convert_legacy_11=convert_legacy_11)
        if p.is_valid and p.normalized not in seen:
            seen.add(p.normalized)
            found.append(p)
    return found


def parse_vn_name(raw_name: object, explicit_salutation: str = "", default_salutation: str = "Anh/Chị") -> Tuple[str, str, str]:
    """Return (full_name, first_name, salutation) formatted cleanly in Vietnamese with gender inference."""
    s = _clean_text(raw_name)
    # Remove leftover phone numbers or trailing delimiters if dirty
    s = re.sub(r"^[\s\-|,.;:/]+|[\s\-|,.;:/]+$", "", s)
    # Fix missing space after English title prefixes like 'Mr.Kim Seog Soon' -> 'Mr. Kim Seog Soon'
    s = re.sub(r"^(Mr|Ms|Mrs)\.([A-Za-zÀ-ỹ])", r"\1. \2", s, flags=re.IGNORECASE)

    salutation = ""
    if explicit_salutation:
        exp_clean = _clean_text(explicit_salutation)
        exp_low = exp_clean.lower()
        if exp_low in ("nam", "male", "m"):
            salutation = "Anh"
        elif exp_low in ("nữ", "nu", "female", "f"):
            salutation = "Chị"
        elif exp_low in SALUTATION_MAP:
            salutation = SALUTATION_MAP[exp_low]
        elif (
            exp_clean
            and exp_low not in _NON_SALUTATION_GENDER_VALS
            and len(exp_clean) <= 12
            and not re.search(r"[\d,/@]", exp_clean)
            and not _ADDRESS_LIKE_RE.search(exp_clean)
        ):
            salutation = exp_clean

    if not s:
        return "", "", salutation or default_salutation

    tokens = [t for t in re.split(r"\s+", s) if t]
    # Detect leading salutation in name like "Anh Nguyễn Văn A", "Ông Hùng", "Mr. Nguyen Dai Dan", or "Chị Lan"
    if tokens:
        first_tok_low = tokens[0].lower()
        if first_tok_low in SALUTATION_MAP and len(tokens) >= 2:
            if not salutation:
                salutation = SALUTATION_MAP[first_tok_low]
            remaining = tokens[1:]
            if len(remaining) == 1:
                clean_tokens = [SALUTATION_MAP[first_tok_low]] + remaining
            else:
                clean_tokens = remaining
        else:
            clean_tokens = tokens
    else:
        clean_tokens = []

    titled_tokens: List[str] = []
    for tok in clean_tokens:
        if tok.upper() in _PRESERVE_ACRONYMS and len(clean_tokens) >= 3:
            titled_tokens.append(tok.upper())
        elif len(tok) > 1:
            titled_tokens.append(tok[0].upper() + tok[1:].lower())
        else:
            titled_tokens.append(tok.upper())

    full_name = " ".join(titled_tokens).strip()
    # For co-owner names like 'Nguyễn Văn Phan - Bà Nguyễn Ngọc Phượng', pick primary (first) owner's given name!
    if " - " in full_name and not _is_company_name(full_name):
        primary_part = full_name.split(" - ", 1)[0].strip()
        primary_toks = [t for t in primary_part.split() if t and t.lower() not in SALUTATION_MAP]
        first_name = primary_toks[-1] if primary_toks else (titled_tokens[-1] if titled_tokens else "")
    else:
        first_name = titled_tokens[-1] if titled_tokens else ""

    if not salutation:
        inferred_gender = infer_vn_gender_from_name(full_name)
        if inferred_gender:
            salutation = gender_to_salutation(inferred_gender, default_salutation=default_salutation)

    return full_name, first_name, salutation or default_salutation


def build_customer_record(
    raw_name: object,
    raw_phone: object,
    note: object = "",
    salutation_raw: object = "",
    default_salutation: str = "Anh/Chị",
    convert_legacy_11: bool = True,
    unit_code: object = "",
    zalo_name: object = "",
    gender_raw: object = "",
) -> CustomerRecord:
    parsed_phone = normalize_vn_phone(raw_phone, convert_legacy_11=convert_legacy_11)
    if not parsed_phone.is_valid and _clean_text(raw_phone):
        best = pick_best_vn_phone(extract_vn_phones(raw_phone, convert_legacy_11=convert_legacy_11))
        if best is not None:
            parsed_phone = best
    exp_sal = _clean_text(salutation_raw) or _clean_text(gender_raw)
    full_name, first_name, salutation = parse_vn_name(
        raw_name,
        explicit_salutation=exp_sal,
        default_salutation=default_salutation,
    )
    zname_clean = _clean_text(zalo_name)
    gender = (
        salutation_to_gender(gender_raw)
        or salutation_to_gender(salutation_raw)
        or salutation_to_gender(salutation)
        or infer_vn_gender_from_name(full_name or zname_clean)
    )
    if gender and salutation in ("", default_salutation):
        salutation = gender_to_salutation(gender, default_salutation=default_salutation)

    return CustomerRecord(
        raw_name=_clean_text(raw_name),
        raw_phone=_clean_text(raw_phone),
        phone=parsed_phone.normalized,
        full_name=full_name,
        first_name=first_name,
        salutation=salutation,
        gender=gender,
        zalo_name=zname_clean,
        carrier=parsed_phone.carrier,
        unit_code=_clean_unit_code(unit_code),
        note=_clean_text(note),
        is_valid=parsed_phone.is_valid,
        parse_note=parsed_phone.note,
    )


def _match_header_index(
    headers: List[str],
    keywords: Tuple[str, ...],
    exact_only: Tuple[str, ...] = (),
    exclude: Tuple[Optional[int], ...] = (),
) -> Optional[int]:
    excluded = {i for i in exclude if i is not None}
    norm_headers = [_strip_accents_lower(_clean_text(h)) for h in headers]
    exact_set = {_strip_accents_lower(k) for k in keywords} | {_strip_accents_lower(k) for k in exact_only}
    sub_list = [_strip_accents_lower(k) for k in keywords]
    # Exact match first
    for idx, h in enumerate(norm_headers):
        if idx in excluded or not h:
            continue
        if h in exact_set:
            return idx
    # Substring match (never uses short exact_only tokens like 'can' to prevent matching 'can tu van'!)
    for idx, h in enumerate(norm_headers):
        if idx in excluded or not h:
            continue
        if any(kw in h for kw in sub_list):
            return idx
    return None


def _detect_columns_by_content(rows: List[List[object]]) -> Tuple[Optional[int], Optional[int], Optional[int], Optional[int]]:
    """Infer phone_col, name_col, unit_col, note_col from sample rows when headers are missing.

    Smartly distinguishes genuine Vietnamese customer names from street addresses, emails, and status codes!
    """
    if not rows:
        return None, None, None, None
    max_cols = max(len(r) for r in rows)
    sample = rows[:40]
    phone_scores = [0] * max_cols
    name_scores = [0] * max_cols
    unit_scores = [0] * max_cols
    text_scores = [0] * max_cols

    for r in sample:
        for col_idx in range(min(len(r), max_cols)):
            val = _clean_text(r[col_idx])
            if not val:
                continue
            p = normalize_vn_phone(val)
            if p.is_valid:
                phone_scores[col_idx] += 3 if len(p.normalized) == 10 else 1
                continue
            if len(val) <= 48 and not _ADDRESS_LIKE_RE.search(val):
                multi_p = [mp for mp in extract_vn_phones(val) if mp.is_valid and len(mp.normalized) == 10]
                if multi_p:
                    phone_scores[col_idx] += 2
                    continue
            if _looks_like_unit_code(val):
                unit_scores[col_idx] += 2
                text_scores[col_idx] += 1
                continue
            if re.search(r"[a-zA-ZÀ-ỹ]", val) and not val.isdigit():
                text_scores[col_idx] += 1
                low = val.lower()
                if "@" in val or "http://" in low or "https://" in low or "www." in low:
                    name_scores[col_idx] -= 4
                elif _ADDRESS_LIKE_RE.search(val):
                    name_scores[col_idx] -= 3
                elif low in SALUTATION_MAP or low in ("ok", "cd", "ho", "yes", "no", "có", "không", "nam", "nữ"):
                    name_scores[col_idx] -= 1
                else:
                    words = [w for w in re.split(r"\s+", val) if w]
                    has_digits = bool(re.search(r"\d", val))
                    if not has_digits and 2 <= len(words) <= 6 and len(val) <= 42:
                        name_scores[col_idx] += 3
                    elif not has_digits and len(words) == 1 and 2 <= len(val) <= 18:
                        name_scores[col_idx] += 1
                    else:
                        name_scores[col_idx] += 1

    phone_col = max(range(max_cols), key=lambda i: phone_scores[i]) if any(s > 0 for s in phone_scores) else None
    name_candidates = [i for i in range(max_cols) if i != phone_col and name_scores[i] > 0]
    if not name_candidates:
        name_candidates = [i for i in range(max_cols) if i != phone_col and text_scores[i] > 0]
    name_col = max(name_candidates, key=lambda i: (name_scores[i], text_scores[i])) if name_candidates else None

    unit_candidates = [i for i in range(max_cols) if i not in (phone_col, name_col) and unit_scores[i] > 0]
    unit_col = max(unit_candidates, key=lambda i: unit_scores[i]) if unit_candidates else None

    note_candidates = [i for i in range(max_cols) if i not in (phone_col, name_col, unit_col) and text_scores[i] > 0]
    note_col = note_candidates[0] if note_candidates else None
    return phone_col, name_col, unit_col, note_col


def _is_column_unit_codes(rows: List[List[object]], col_idx: int) -> bool:
    """Check whether a 'Sản phẩm' column actually stores concise unit codes (e.g. S1.02-1205)."""
    non_empty = 0
    matched = 0
    for r in rows[:30]:
        if col_idx >= len(r):
            continue
        val = _clean_unit_code(r[col_idx])
        if not val:
            continue
        non_empty += 1
        if _looks_like_unit_code(val):
            matched += 1
    return non_empty > 0 and (matched / non_empty) >= 0.5


def _find_all_phone_header_indices(headers: List[str], exclude: Tuple[Optional[int], ...] = ()) -> List[int]:
    """Return all phone-like columns ranked so mobile/Zalo columns come before landline/fax columns."""
    excluded = {i for i in exclude if i is not None}
    norm_headers = [_strip_accents_lower(_clean_text(h)) for h in headers]
    sub_list = [_strip_accents_lower(k) for k in PHONE_HEADER_KEYWORDS]
    zalo_name_list = [_strip_accents_lower(k) for k in ZALO_NAME_HEADER_KEYWORDS]
    exclude_phone_list = [_strip_accents_lower(k) for k in _PHONE_HEADER_EXCLUDE_KEYWORDS]
    ranked: List[Tuple[int, int]] = []
    for idx, h in enumerate(norm_headers):
        if idx in excluded or not h:
            continue
        # Never confuse 'Tên Zalo', 'Địa chỉ liên hệ', 'Người liên hệ', 'Email', 'CCCD/CMND' with a phone column!
        if any(zk in h for zk in zalo_name_list):
            continue
        if any(ek in h for ek in exclude_phone_list):
            continue
        if any(kw in h for kw in sub_list):
            prio = 0
            if any(k in h for k in ("di dong", "mobile", "sdt", "so dien thoai", "dtdd", "zalo")):
                prio = 2
            elif "fax" in h or "ban" in h or "co dinh" in h:
                prio = -1
            else:
                prio = 1
            ranked.append((prio, -idx))
    ranked.sort(reverse=True)
    return [-neg_idx for _, neg_idx in ranked]


def _is_valid_salutation_cell(val: object) -> bool:
    s = _clean_text(val).lower()
    return bool(s) and s in SALUTATION_MAP


def _is_safe_phone_rescue_cell(val: object) -> bool:
    s = _clean_text(val)
    if not s or len(s) > 48:
        return False
    if _ADDRESS_LIKE_RE.search(s):
        return False
    return True


def _is_skip_sheet_name(sheet_name: str) -> bool:
    norm = _strip_accents_lower(_clean_text(sheet_name))
    return any(kw in norm for kw in _SKIP_SHEET_NAME_KEYWORDS)


_BANNER_TITLE_KEYWORDS = (
    "danh sach",
    "bang tong hop",
    "bang ke",
    "thong ke",
    "bao cao",
    "du an ",
)


def _is_single_cell_banner_row(cand_row: List[str]) -> bool:
    """Return True if a row looks like a merged single-cell sheet title banner above the real table headers."""
    non_empty = [c for c in cand_row if c]
    if len(non_empty) != 1 or len(cand_row) < 2:
        return False
    norm = _strip_accents_lower(non_empty[0])
    if any(bk in norm for bk in _BANNER_TITLE_KEYWORDS):
        return True
    # Long multi-word title in a single cell across a multi-column sheet
    return len(non_empty[0]) > 24 and len(norm.split()) >= 4


def _sheet_has_named_structure(rows: List[List[object]]) -> bool:
    """Return True if a worksheet looks like a customer table (has headers or >=2 cols with names + phones)."""
    non_empty = [r for r in rows if any(_clean_text(c) for c in r)]
    if not non_empty:
        return False
    for idx in range(min(5, len(non_empty))):
        cand = [_clean_text(c) for c in non_empty[idx]]
        if any(normalize_vn_phone(c).is_valid for c in cand):
            break
        if _is_single_cell_banner_row(cand):
            continue
        zn = _match_header_index(cand, ZALO_NAME_HEADER_KEYWORDS)
        ps = _find_all_phone_header_indices(cand, exclude=(zn,))
        p0 = ps[0] if ps else None
        nm = _match_header_index(cand, NAME_HEADER_KEYWORDS, exclude=(p0, zn, *ps[1:]))
        if nm is not None or (p0 is not None and len([c for c in cand if c]) >= 2):
            return True
    # Headerless check: at least 2 sample rows have >= 2 non-empty cells including alphabetic name text
    named_rows = 0
    for r in non_empty[:25]:
        cells = [_clean_text(c) for c in r if _clean_text(c)]
        if len(cells) >= 2 and any(
            re.search(r"[A-Za-zÀ-ỹ]{2,}", c) and not normalize_vn_phone(c).is_valid and "@" not in c
            for c in cells
        ):
            named_rows += 1
    return named_rows >= max(1, min(3, len(non_empty)))


def parse_rows(
    rows: List[List[object]],
    default_salutation: str = "Anh/Chị",
    deduplicate: bool = True,
    single_best_phone: bool = True,
) -> Tuple[List[CustomerRecord], int]:
    """Parse 2D tabular rows into CustomerRecords. Returns (records, skipped_duplicates).

    When single_best_phone=True (default), each customer row selects the single best valid VN mobile phone
    across phone cells/columns (never picking a landline or junk number when a valid VN mobile exists).
    Also automatically handles:
    - 'Người liên lạc' / contact-person substitution when 'Họ tên Khách Hàng' is a company
    - Shifted-left pasted rows (e.g. phone/gender/unit shifted 1 col left on part of a sheet)
    - Orphan scratch columns beyond the table header (e.g. Col P phone dumps with blank customer cols)
    """
    cleaned_rows = [list(r) for r in rows if any(_clean_text(c) for c in r)]
    if not cleaned_rows:
        return [], 0

    header_row_idx: Optional[int] = None
    max_hdr_col: int = -1
    phone_col: Optional[int] = None
    extra_phone_cols: List[int] = []
    zalo_name_col: Optional[int] = None
    unit_col: Optional[int] = None
    name_col: Optional[int] = None
    contact_col: Optional[int] = None
    sal_col: Optional[int] = None
    note_col: Optional[int] = None
    best_hdr_score: Optional[Tuple[int, int, int, int, int]] = None

    # Scan up to first 5 rows and pick the strongest multi-column header row (skipping merged title banners!)
    for idx in range(min(5, len(cleaned_rows))):
        cand_row = [_clean_text(c) for c in cleaned_rows[idx]]
        # If this row already contains a valid VN phone number, it's data (never a header)
        if any(normalize_vn_phone(c).is_valid for c in cand_row):
            break
        if _is_single_cell_banner_row(cand_row):
            continue
        zn_col = _match_header_index(cand_row, ZALO_NAME_HEADER_KEYWORDS)
        all_p_cols = _find_all_phone_header_indices(cand_row, exclude=(zn_col,))
        p_col = all_p_cols[0] if all_p_cols else None
        p_extras = all_p_cols[1:] if len(all_p_cols) > 1 else []
        u_col = _match_header_index(
            cand_row,
            UNIT_CODE_HEADER_KEYWORDS,
            exact_only=UNIT_CODE_HEADER_EXACT,
            exclude=(p_col, zn_col, *p_extras),
        )
        n_col = _match_header_index(cand_row, NAME_HEADER_KEYWORDS, exclude=(p_col, zn_col, u_col, *p_extras))
        ct_col = _match_header_index(
            cand_row,
            CONTACT_NAME_HEADER_KEYWORDS,
            exclude=(p_col, zn_col, u_col, n_col, *p_extras),
        )
        if n_col is None and ct_col is not None:
            n_col, ct_col = ct_col, None
        s_col = _match_header_index(
            cand_row,
            SALUTATION_HEADER_KEYWORDS,
            exclude=(p_col, zn_col, u_col, n_col, ct_col, *p_extras),
        )
        nt_col = _match_header_index(
            cand_row,
            NOTE_HEADER_KEYWORDS,
            exclude=(p_col, zn_col, u_col, n_col, ct_col, s_col, *p_extras),
        )

        if p_col is not None or n_col is not None or u_col is not None or zn_col is not None:
            matched_cnt = sum(x is not None for x in (p_col, zn_col, u_col, n_col, ct_col, s_col, nt_col))
            if idx == 0 or p_col is not None or matched_cnt >= 2:
                non_empty_hdr_idxs = [i for i, h in enumerate(cand_row) if h]
                cand_score = (
                    matched_cnt,
                    1 if p_col is not None else 0,
                    1 if n_col is not None else 0,
                    len(non_empty_hdr_idxs),
                    -idx,
                )
                if best_hdr_score is None or cand_score > best_hdr_score:
                    best_hdr_score = cand_score
                    header_row_idx = idx
                    max_hdr_col = max(non_empty_hdr_idxs) if non_empty_hdr_idxs else (len(cand_row) - 1)
                    phone_col, extra_phone_cols, zalo_name_col, unit_col, name_col, contact_col, sal_col, note_col = (
                        p_col, p_extras, zn_col, u_col, n_col, ct_col, s_col, nt_col
                    )

    has_header = header_row_idx is not None
    data_rows = cleaned_rows[header_row_idx + 1 :] if has_header else cleaned_rows

    # If a spreadsheet named the unit-code column 'Sản phẩm' with no explicit 'Mã căn' column, detect unit codes cleanly
    if has_header and unit_col is None and note_col is not None:
        hdr_norm = _strip_accents_lower(_clean_text(cleaned_rows[header_row_idx][note_col]))
        if "san pham" in hdr_norm and _is_column_unit_codes(data_rows, note_col):
            unit_col = note_col
            note_col = _match_header_index(
                [_clean_text(c) for c in cleaned_rows[header_row_idx]],
                NOTE_HEADER_KEYWORDS,
                exclude=(phone_col, zalo_name_col, unit_col, name_col, contact_col, sal_col, *extra_phone_cols),
            )

    if phone_col is None:
        inferred_phone, inferred_name, inferred_unit, inferred_note = _detect_columns_by_content(data_rows)
        phone_col = inferred_phone
        if name_col is None:
            name_col = inferred_name
        if unit_col is None and not has_header:
            unit_col = inferred_unit
        if note_col is None:
            note_col = inferred_note

    records: List[CustomerRecord] = []
    seen_phones = set()
    dup_count = 0

    for row in data_rows:
        # Skip orphan scratch rows where all headered table columns are empty (e.g. Col P phone dumps!)
        if has_header and max_hdr_col >= 0:
            if not any(_clean_text(c) for c in row[: max_hdr_col + 1]):
                continue

        # Single-column mixed text fallback (e.g. "Nguyễn Văn A - 0912345678")
        if phone_col is None or (len(row) == 1):
            line = " ".join(_clean_text(c) for c in row if _clean_text(c))
            parsed_line = parse_free_text_line(line, default_salutation=default_salutation, single_best_phone=single_best_phone)
            for rec in parsed_line:
                if deduplicate and rec.is_valid and rec.phone in seen_phones:
                    dup_count += 1
                    continue
                if rec.is_valid:
                    seen_phones.add(rec.phone)
                records.append(rec)
            continue

        raw_phone = row[phone_col] if phone_col < len(row) else ""
        raw_name = row[name_col] if (name_col is not None and name_col < len(row)) else ""
        raw_contact = row[contact_col] if (contact_col is not None and contact_col < len(row)) else ""
        raw_zname = row[zalo_name_col] if (zalo_name_col is not None and zalo_name_col < len(row)) else ""
        raw_unit = row[unit_col] if (unit_col is not None and unit_col < len(row)) else ""
        raw_note = row[note_col] if (note_col is not None and note_col < len(row)) else ""
        raw_sal = row[sal_col] if (sal_col is not None and sal_col < len(row)) else ""

        # Detect rows shifted left by 1 column (e.g. pasted from a 12-col sheet without 'Họ tên' into a 13-col sheet!)
        shifted_left = False
        if (
            has_header
            and sal_col is not None
            and sal_col >= 1
            and not _is_valid_salutation_cell(raw_sal)
            and _clean_text(raw_sal).lower() not in _NON_SALUTATION_GENDER_VALS
            and (sal_col - 1) < len(row)
            and (
                _is_valid_salutation_cell(row[sal_col - 1])
                or _clean_text(row[sal_col - 1]).lower() in _NON_SALUTATION_GENDER_VALS
            )
        ):
            raw_sal = row[sal_col - 1]
            if contact_col == sal_col - 1:
                raw_contact = ""
            # Check if phone_col is empty OR non-phone (e.g. email shifted into phone_col!) while phone_col-1 has phone
            raw_p_str = _clean_text(raw_phone)
            if (
                phone_col >= 1
                and (phone_col - 1) < len(row)
                and (not raw_p_str or "@" in raw_p_str or not extract_vn_phones(raw_phone))
                and _is_safe_phone_rescue_cell(row[phone_col - 1])
            ):
                shifted_left = True
                raw_phone = row[phone_col - 1]
            if shifted_left:
                if unit_col is not None and unit_col >= 1 and (unit_col - 1) < len(row):
                    left_unit = _clean_unit_code(row[unit_col - 1])
                    if left_unit and _looks_like_unit_code(left_unit):
                        raw_unit = row[unit_col - 1]
                if note_col is not None and note_col >= 1 and (note_col - 1) < len(row):
                    left_note = _clean_text(row[note_col - 1])
                    if left_note and not _looks_like_unit_code(left_note):
                        raw_note = row[note_col - 1]

        # Guard against a float area (e.g. 89.59 m2) shifted into 'Mã căn' when left neighbor holds real unit code (e.g. 'T3-0801')
        if (
            has_header
            and isinstance(raw_unit, float)
            and unit_col is not None
            and unit_col >= 1
            and (unit_col - 1) < len(row)
        ):
            left_u = _clean_unit_code(row[unit_col - 1])
            if left_u and re.search(r"[A-Za-z]", left_u) and _looks_like_unit_code(left_u):
                raw_unit = row[unit_col - 1]
                if note_col == unit_col - 1:
                    raw_note = ""

        # If 'Họ tên Khách Hàng' is empty or a company name while 'Người liên lạc' has a real person's name,
        # use the real contact person as the customer name and preserve the company in 'Ghi chú'!
        clean_name_txt = _clean_text(raw_name)
        clean_contact_txt = _clean_text(raw_contact)
        clean_sal_txt = _clean_text(raw_sal)
        is_comp_gender = clean_sal_txt.lower() in (_NON_SALUTATION_GENDER_VALS - {"vk"})
        if clean_contact_txt and not _is_valid_salutation_cell(clean_contact_txt):
            is_comp_row = (
                not clean_name_txt
                or _is_company_name(clean_name_txt)
                or is_comp_gender
            )
            if (
                is_comp_row
                and clean_contact_txt.lower() != clean_name_txt.lower()
                and not _is_company_name(clean_contact_txt)
                and not _ADDRESS_LIKE_RE.search(clean_contact_txt)
            ):
                if clean_name_txt:
                    comp_tag = f"Cty: {clean_name_txt}"
                    note_txt = _clean_text(raw_note)
                    raw_note = f"{note_txt} | {comp_tag}" if (note_txt and comp_tag.lower() not in note_txt.lower()) else (note_txt or comp_tag)
                raw_name = clean_contact_txt
                if is_comp_gender:
                    raw_sal = ""

        # Collect candidates from primary + secondary phone columns (e.g. SĐT 1 / SĐT 2 / Di động)
        all_candidates: List[ParsedPhone] = []
        seen_cand_nums = set()
        if shifted_left and _clean_text(raw_phone):
            for cand in extract_vn_phones(raw_phone):
                if cand.is_valid and cand.normalized not in seen_cand_nums:
                    seen_cand_nums.add(cand.normalized)
                    all_candidates.append(cand)
        if not all_candidates:
            for pcol in [phone_col] + list(extra_phone_cols):
                if pcol is None or pcol >= len(row):
                    continue
                cell_val = row[pcol]
                if not _clean_text(cell_val):
                    continue
                for cand in extract_vn_phones(cell_val):
                    if cand.is_valid and cand.normalized not in seen_cand_nums:
                        seen_cand_nums.add(cand.normalized)
                        all_candidates.append(cand)

        # Rescue phone from shifted adjacent column (phone_col - 1 / phone_col + 1) when phone_col is blank!
        if not all_candidates and not _clean_text(raw_phone) and has_header:
            excluded_rescue = {name_col, contact_col, zalo_name_col, unit_col, sal_col}
            for neighbor in (phone_col - 1, phone_col + 1):
                if neighbor is None or neighbor < 0 or neighbor > max_hdr_col or neighbor >= len(row):
                    continue
                if neighbor in excluded_rescue:
                    continue
                nval = row[neighbor]
                if not _is_safe_phone_rescue_cell(nval):
                    continue
                rescued_n = [p for p in extract_vn_phones(nval) if p.is_valid and len(p.normalized) == 10]
                if rescued_n:
                    all_candidates = rescued_n
                    raw_phone = nval
                    break

        # Rescue phone numbers accidentally typed into the Name column when Phone columns have no valid VN phone
        if not all_candidates and _clean_text(raw_name):
            rescued = extract_vn_phones(raw_name)
            if rescued and normalize_vn_phone(raw_name).is_valid:
                all_candidates = rescued
                raw_phone, raw_name = raw_name, ""

        # Extract either the single best VN phone (default) or all valid VN phones (split mode)
        row_records: List[CustomerRecord] = []
        if all_candidates:
            fallback_name = _clean_text(raw_name)
            if not fallback_name and len(all_candidates) == 1 and _clean_text(raw_phone):
                mixed = parse_free_text_line(_clean_text(raw_phone), default_salutation=default_salutation, single_best_phone=True)
                if mixed and mixed[0].is_valid and mixed[0].full_name and not normalize_vn_phone(mixed[0].full_name).is_valid:
                    fallback_name = mixed[0].raw_name
            chosen_phones = [pick_best_vn_phone(all_candidates)] if single_best_phone else all_candidates
            for mp in chosen_phones:
                if mp is None:
                    continue
                row_records.append(
                    build_customer_record(
                        fallback_name,
                        mp.raw or mp.normalized,
                        raw_note,
                        raw_sal,
                        default_salutation,
                        unit_code=raw_unit,
                        zalo_name=raw_zname,
                    )
                )
        else:
            row_records.append(
                build_customer_record(
                    raw_name,
                    raw_phone,
                    raw_note,
                    raw_sal,
                    default_salutation,
                    unit_code=raw_unit,
                    zalo_name=raw_zname,
                )
            )

        for rec in row_records:
            if not rec.raw_phone and not rec.raw_name and not rec.zalo_name:
                continue
            if deduplicate and rec.is_valid and rec.phone in seen_phones:
                dup_count += 1
                continue
            if rec.is_valid:
                seen_phones.add(rec.phone)
            records.append(rec)

    return records, dup_count


def parse_workbook_sheets(
    sheets: List[Tuple[str, List[List[object]]]],
    default_salutation: str = "Anh/Chị",
    deduplicate: bool = True,
    single_best_phone: bool = True,
) -> Tuple[List[CustomerRecord], int]:
    """Parse multi-sheet Excel workbooks intelligently:
    - Skips report/summary/excluded sheets ('Kết quả phiên chạy', 'Bị loại', 'SĐT bổ sung', ...) when customer sheets exist.
    - Prefers structured/named customer sheets over raw single-column phone dumps ('Sheet1').
    - Deduplicates valid phones cleanly across all sheets (preserving first occurrence with full Name/Mã căn!).
    """
    non_empty = [(name, rows) for name, rows in sheets if any(any(_clean_text(c) for c in r) for r in rows)]
    if not non_empty:
        return [], 0
    if len(non_empty) == 1:
        return parse_rows(
            non_empty[0][1],
            default_salutation=default_salutation,
            deduplicate=deduplicate,
            single_best_phone=single_best_phone,
        )

    # Filter out known report/summary/excluded sheets whenever real data sheets exist
    primary_sheets = [(n, r) for n, r in non_empty if not _is_skip_sheet_name(n)]
    if not primary_sheets:
        primary_sheets = [non_empty[0]]

    named_sheets = [(n, r) for n, r in primary_sheets if _sheet_has_named_structure(r)]
    target_sheets = named_sheets if named_sheets else primary_sheets

    all_records: List[CustomerRecord] = []
    seen_phones = set()
    total_dups = 0

    for sheet_name, rows in target_sheets:
        sheet_recs, sheet_dups = parse_rows(
            rows,
            default_salutation=default_salutation,
            deduplicate=deduplicate,
            single_best_phone=single_best_phone,
        )
        total_dups += sheet_dups
        for rec in sheet_recs:
            if deduplicate and rec.is_valid and rec.phone in seen_phones:
                total_dups += 1
                continue
            if rec.is_valid:
                seen_phones.add(rec.phone)
            if not rec.note and sheet_name and not re.fullmatch(r"sheet\s*\d+", sheet_name.strip(), re.IGNORECASE):
                rec.note = sheet_name.strip()
            all_records.append(rec)

    return all_records, total_dups


def parse_free_text_line(
    line: str,
    default_salutation: str = "Anh/Chị",
    single_best_phone: bool = True,
) -> List[CustomerRecord]:
    """Parse a single line like 'Nguyễn Văn An - 0912.345.678' or '0912345678 Chị Lan'."""
    text = _clean_text(line)
    if not text:
        return []

    # First check structured delimited text (tab, pipe, semicolon, comma)
    for sep in ("\t", "|", ";", ","):
        if sep in text:
            parts = [p.strip() for p in text.split(sep) if p.strip()]
            phone_cands: List[ParsedPhone] = []
            other_parts: List[str] = []
            for p in parts:
                np = normalize_vn_phone(p)
                if np.is_valid:
                    phone_cands.append(np)
                else:
                    other_parts.append(p)
            if phone_cands:
                unit_part = ""
                remaining_parts: List[str] = []
                for op in other_parts:
                    if not unit_part and _looks_like_unit_code(op):
                        unit_part = op
                    else:
                        remaining_parts.append(op)
                name_part = remaining_parts[0] if remaining_parts else ""
                note_part = " | ".join(remaining_parts[1:]) if len(remaining_parts) > 1 else ""
                chosen = [pick_best_vn_phone(phone_cands)] if single_best_phone else phone_cands
                return [
                    build_customer_record(
                        name_part,
                        ph.raw or ph.normalized,
                        note_part,
                        default_salutation=default_salutation,
                        unit_code=unit_part,
                    )
                    for ph in chosen
                    if ph is not None
                ]

    # Regex search for embedded VN phone number(s) in freeform text
    matches = [m for m in VN_PHONE_INLINE_RE.finditer(text) if normalize_vn_phone(m.group(0)).is_valid]
    if matches:
        first_m = matches[0]
        last_m = matches[-1]
        left = text[:first_m.start()].strip(" -|,.;:/()")
        right = text[last_m.end():].strip(" -|,.;:/()")
        if left and right:
            raw_name, raw_note = left, right
        else:
            raw_name, raw_note = (left or right), ""
        cands = [normalize_vn_phone(m.group(0).strip()) for m in matches]
        chosen = [pick_best_vn_phone(cands)] if single_best_phone else cands
        return [
            build_customer_record(raw_name, ph.raw or ph.normalized, raw_note, default_salutation=default_salutation)
            for ph in chosen
            if ph is not None
        ]

    # Fallback: treat whole line as phone attempt
    return [build_customer_record("", text, "", default_salutation=default_salutation)]


def parse_pasted_text(
    text: str,
    default_salutation: str = "Anh/Chị",
    deduplicate: bool = True,
    single_best_phone: bool = True,
) -> Tuple[List[CustomerRecord], int]:
    """Parse multi-line pasted customer data (supports tabular or freeform lines)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], 0

    # If majority of lines are tab or comma/semicolon separated with >=2 cols, parse as table
    for sep in ("\t", ";", "|", ","):
        if sum(1 for ln in lines[:10] if sep in ln) >= max(2, len(lines[:10]) // 2 + 1):
            reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=sep)
            rows = [r for r in reader]
            return parse_rows(
                rows,
                default_salutation=default_salutation,
                deduplicate=deduplicate,
                single_best_phone=single_best_phone,
            )

    records: List[CustomerRecord] = []
    seen = set()
    dup = 0
    for ln in lines:
        for rec in parse_free_text_line(ln, default_salutation=default_salutation, single_best_phone=single_best_phone):
            if deduplicate and rec.is_valid and rec.phone in seen:
                dup += 1
                continue
            if rec.is_valid:
                seen.add(rec.phone)
            records.append(rec)
    return records, dup


def _decode_biff_rk(rk: int) -> float | int:
    div100 = bool(rk & 0x01)
    is_int = bool(rk & 0x02)
    if is_int:
        val = rk >> 2
        if rk & 0x80000000:
            val -= 0x40000000
        res: float | int = val / 100.0 if div100 else val
    else:
        raw = struct.pack("<II", 0, rk & 0xFFFFFFFC)
        res = struct.unpack("<d", raw)[0]
        if div100:
            res /= 100.0
    if isinstance(res, float) and res.is_integer():
        return int(res)
    return res


def _read_ole2_workbook_stream(data: bytes) -> bytes:
    """Extract the 'Workbook' (or 'Book') binary stream from an OLE2 Compound Binary (.xls) file."""
    if len(data) < 512 or data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("Not an OLE2 .xls file")

    sector_shift = struct.unpack_from("<H", data, 30)[0]
    mini_sector_shift = struct.unpack_from("<H", data, 32)[0]
    sector_size = 1 << sector_shift
    mini_sector_size = 1 << mini_sector_shift

    first_dir_sec = struct.unpack_from("<I", data, 48)[0]
    mini_cutoff = struct.unpack_from("<I", data, 56)[0]
    first_minifat_sec = struct.unpack_from("<I", data, 60)[0]
    num_minifat_secs = struct.unpack_from("<I", data, 64)[0]
    first_difat_sec = struct.unpack_from("<I", data, 68)[0]
    num_difat_secs = struct.unpack_from("<I", data, 72)[0]

    def sec_off(sid: int) -> int:
        return (sid + 1) * sector_size

    fat_sids = [s for s in struct.unpack_from("<109I", data, 76) if s < 0xFFFFFFFC]
    difat_sid = first_difat_sec
    for _ in range(num_difat_secs):
        if difat_sid >= 0xFFFFFFFC:
            break
        off = sec_off(difat_sid)
        entries_per_sec = sector_size // 4 - 1
        if off + sector_size > len(data):
            break
        sids = struct.unpack_from(f"<{entries_per_sec}I", data, off)
        fat_sids.extend(s for s in sids if s < 0xFFFFFFFC)
        difat_sid = struct.unpack_from("<I", data, off + entries_per_sec * 4)[0]

    fat: List[int] = []
    per_sec = sector_size // 4
    for fsid in fat_sids:
        off = sec_off(fsid)
        if off + sector_size <= len(data):
            fat.extend(struct.unpack_from(f"<{per_sec}I", data, off))

    def read_chain(start_sid: int) -> bytes:
        out = bytearray()
        sid = start_sid
        visited = set()
        while sid < 0xFFFFFFFC and sid not in visited and sid < len(fat):
            visited.add(sid)
            off = sec_off(sid)
            out.extend(data[off : off + sector_size])
            sid = fat[sid]
        return bytes(out)

    dir_bytes = read_chain(first_dir_sec)
    root_start = 0xFFFFFFFE
    root_size = 0
    found_entry = None
    for i in range(0, len(dir_bytes), 128):
        entry = dir_bytes[i : i + 128]
        if len(entry) < 128:
            break
        name_len = struct.unpack_from("<H", entry, 64)[0]
        obj_type = entry[66]
        if obj_type == 0 or name_len < 2 or name_len > 64:
            continue
        name = entry[: name_len - 2].decode("utf-16le", errors="ignore")
        start_sid = struct.unpack_from("<I", entry, 116)[0]
        stream_size = struct.unpack_from("<Q", entry, 120)[0]
        if sector_size == 512:
            stream_size &= 0xFFFFFFFF
        if obj_type == 5:
            root_start, root_size = start_sid, stream_size
        elif obj_type == 2 and name.lower() in ("workbook", "book"):
            found_entry = (start_sid, stream_size)

    if found_entry is None:
        raise ValueError("Workbook stream not found in .xls file")

    wb_start, wb_size = found_entry
    if wb_size >= mini_cutoff:
        return read_chain(wb_start)[:wb_size]

    mini_stream = read_chain(root_start)[:root_size]
    minifat_bytes = read_chain(first_minifat_sec)[: num_minifat_secs * sector_size]
    minifat = list(struct.unpack_from(f"<{len(minifat_bytes) // 4}I", minifat_bytes, 0))
    out = bytearray()
    sid = wb_start
    visited = set()
    while sid < 0xFFFFFFFC and sid not in visited and sid < len(minifat):
        visited.add(sid)
        off = sid * mini_sector_size
        out.extend(mini_stream[off : off + mini_sector_size])
        sid = minifat[sid]
    return bytes(out)[:wb_size]


def _parse_biff8_sst(records: List[Tuple[int, bytes]]) -> List[str]:
    """Decode BIFF8 Shared String Table (SST + CONTINUE records) into Python strings."""
    if not records or len(records[0][1]) < 8:
        return []
    _total, unique_count = struct.unpack_from("<II", records[0][1], 0)
    chunks = [records[0][1]] + [d for _, d in records[1:]]
    ci = 0
    pos = 8

    def take_bytes(n: int) -> bytes:
        nonlocal ci, pos
        out = bytearray()
        while len(out) < n and ci < len(chunks):
            avail = len(chunks[ci]) - pos
            take = min(n - len(out), avail)
            out.extend(chunks[ci][pos : pos + take])
            pos += take
            if pos >= len(chunks[ci]):
                ci += 1
                pos = 0
        return bytes(out)

    def skip_bytes(n: int) -> None:
        nonlocal ci, pos
        rem = n
        while rem > 0 and ci < len(chunks):
            avail = len(chunks[ci]) - pos
            if rem < avail:
                pos += rem
                return
            rem -= avail
            ci += 1
            pos = 0

    strings: List[str] = []
    for _ in range(unique_count):
        if ci >= len(chunks):
            break
        if pos >= len(chunks[ci]):
            ci += 1
            pos = 0
            if ci >= len(chunks):
                break
        hdr = take_bytes(3)
        if len(hdr) < 3:
            break
        cch, flags = struct.unpack_from("<HB", hdr, 0)
        is_u16 = bool(flags & 0x01)
        has_ext = bool(flags & 0x04)
        has_rich = bool(flags & 0x08)
        rt_runs = struct.unpack("<H", take_bytes(2))[0] if has_rich else 0
        ext_sz = struct.unpack("<I", take_bytes(4))[0] if has_ext else 0

        parts: List[str] = []
        rem_chars = cch
        while rem_chars > 0 and ci < len(chunks):
            if pos >= len(chunks[ci]):
                ci += 1
                pos = 0
                if ci >= len(chunks):
                    break
                cont_flag = chunks[ci][pos]
                pos += 1
                is_u16 = bool(cont_flag & 0x01)
            bpc = 2 if is_u16 else 1
            avail_chars = (len(chunks[ci]) - pos) // bpc
            if avail_chars <= 0:
                ci += 1
                pos = 0
                if ci < len(chunks):
                    cont_flag = chunks[ci][pos]
                    pos += 1
                    is_u16 = bool(cont_flag & 0x01)
                continue
            take = min(rem_chars, avail_chars)
            raw = chunks[ci][pos : pos + take * bpc]
            pos += take * bpc
            parts.append(raw.decode("utf-16le" if is_u16 else "latin1", errors="replace"))
            rem_chars -= take

        if rt_runs:
            skip_bytes(rt_runs * 4)
        if ext_sz:
            skip_bytes(ext_sz)
        strings.append("".join(parts))

    return strings


def _read_xls_biff8_sheets(path: Path) -> List[Tuple[str, List[List[object]]]]:
    """Zero-dependency pure-Python BIFF8 (.xls) reader supporting ALL worksheets cleanly and fast."""
    wb_stream = _read_ole2_workbook_stream(path.read_bytes())
    pos = 0
    n = len(wb_stream)
    codepage = 1252
    sheets_meta: List[Tuple[int, int, str]] = []
    sst: List[str] = []

    while pos + 4 <= n:
        rec_id, rec_len = struct.unpack_from("<HH", wb_stream, pos)
        pos += 4
        rec_data = wb_stream[pos : pos + rec_len]
        pos += rec_len

        if rec_id == 0x0042 and len(rec_data) >= 2:  # CODEPAGE
            codepage = struct.unpack_from("<H", rec_data, 0)[0]
        elif rec_id == 0x0085 and len(rec_data) >= 8:  # BOUNDSHEET
            sheet_off, _vis, sheet_type = struct.unpack_from("<IBB", rec_data, 0)
            cch = rec_data[6]
            flags = rec_data[7]
            if flags & 0x01:
                sname = rec_data[8 : 8 + cch * 2].decode("utf-16le", errors="replace")
            else:
                sname = rec_data[8 : 8 + cch].decode("latin1", errors="replace")
            sheets_meta.append((sheet_off, sheet_type, sname))
        elif rec_id == 0x00FC:  # SST
            sst_recs = [(rec_id, rec_data)]
            while pos + 4 <= n:
                nid, nlen = struct.unpack_from("<HH", wb_stream, pos)
                if nid != 0x003C:
                    break
                pos += 4
                sst_recs.append((nid, wb_stream[pos : pos + nlen]))
                pos += nlen
            sst = _parse_biff8_sst(sst_recs)
        elif rec_id == 0x000A:  # EOF globals
            break

    cp_name = {1252: "cp1252", 1258: "cp1258", 1200: "utf-16le"}.get(codepage, "cp1252")
    out_sheets: List[Tuple[str, List[List[object]]]] = []

    for sheet_off, sheet_type, sname in sheets_meta:
        if sheet_type != 0:
            continue
        cells: Dict[Tuple[int, int], object] = {}
        max_r = -1
        max_c = -1
        p = sheet_off
        pending_formula_rc: Optional[Tuple[int, int]] = None
        bof_depth = 0

        while p + 4 <= n:
            rid, rlen = struct.unpack_from("<HH", wb_stream, p)
            p += 4
            rdata = wb_stream[p : p + rlen]
            p += rlen

            if rid == 0x0809:
                bof_depth += 1
                continue
            if rid == 0x000A:
                bof_depth -= 1
                if bof_depth <= 0:
                    break
                continue
            if bof_depth > 1:
                continue

            if rid == 0x00FD and len(rdata) >= 10:  # LABELSST
                r, c, _xf, idx = struct.unpack_from("<HHHI", rdata, 0)
                cells[(r, c)] = sst[idx] if idx < len(sst) else ""
                max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x0204 and len(rdata) >= 9:  # LABEL
                r, c, _xf, cch = struct.unpack_from("<HHHH", rdata, 0)
                flags = rdata[8]
                val = (
                    rdata[9 : 9 + cch * 2].decode("utf-16le", errors="replace")
                    if (flags & 0x01)
                    else rdata[9 : 9 + cch].decode(cp_name, errors="replace")
                )
                cells[(r, c)] = val
                max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x0203 and len(rdata) >= 14:  # NUMBER
                r, c, _xf = struct.unpack_from("<HHH", rdata, 0)
                num = struct.unpack_from("<d", rdata, 6)[0]
                cells[(r, c)] = int(num) if num.is_integer() else num
                max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x027E and len(rdata) >= 10:  # RK
                r, c, _xf, rk = struct.unpack_from("<HHHI", rdata, 0)
                cells[(r, c)] = _decode_biff_rk(rk)
                max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x00BD and len(rdata) >= 6:  # MULRK
                r, col_first = struct.unpack_from("<HH", rdata, 0)
                col_last = struct.unpack_from("<H", rdata, len(rdata) - 2)[0]
                off = 4
                for c in range(col_first, col_last + 1):
                    if off + 6 > len(rdata) - 2:
                        break
                    _xf, rk = struct.unpack_from("<HI", rdata, off)
                    off += 6
                    cells[(r, c)] = _decode_biff_rk(rk)
                    max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x0006 and len(rdata) >= 14:  # FORMULA
                r, c, _xf = struct.unpack_from("<HHH", rdata, 0)
                res_bytes = rdata[6:14]
                if res_bytes[6] == 0xFF and res_bytes[7] == 0xFF:
                    if res_bytes[0] == 0:
                        pending_formula_rc = (r, c)
                    elif res_bytes[0] == 1:
                        cells[(r, c)] = bool(res_bytes[2])
                        max_r, max_c = max(max_r, r), max(max_c, c)
                else:
                    num = struct.unpack("<d", res_bytes)[0]
                    cells[(r, c)] = int(num) if num.is_integer() else num
                    max_r, max_c = max(max_r, r), max(max_c, c)
            elif rid == 0x0207 and pending_formula_rc is not None and len(rdata) >= 3:  # STRING
                r, c = pending_formula_rc
                pending_formula_rc = None
                cch, flags = struct.unpack_from("<HB", rdata, 0)
                val = (
                    rdata[3 : 3 + cch * 2].decode("utf-16le", errors="replace")
                    if (flags & 0x01)
                    else rdata[3 : 3 + cch].decode(cp_name, errors="replace")
                )
                cells[(r, c)] = val
                max_r, max_c = max(max_r, r), max(max_c, c)
            else:
                if rid != 0x04BC:
                    pending_formula_rc = None

        rows: List[List[object]] = []
        if max_r >= 0 and max_c >= 0:
            for r in range(max_r + 1):
                row = [cells.get((r, c), "") for c in range(max_c + 1)]
                if any(v != "" for v in row):
                    rows.append(row)
        out_sheets.append((sname, rows))

    return out_sheets


class _HTMLTableExtractor(HTMLParser):
    """Lightweight stdlib HTML <table> extractor for Vietnamese CRM/ERP web-exported '.xls' files."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: List[List[List[str]]] = []
        self._in_table = 0
        self._cur_table: List[List[str]] = []
        self._in_row = False
        self._cur_row: List[str] = []
        self._in_cell = False
        self._cell_buf: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table += 1
            if self._in_table == 1:
                self._cur_table = []
        elif self._in_table == 1 and t == "tr":
            self._in_row = True
            self._cur_row = []
        elif self._in_row and t in ("td", "th"):
            self._in_cell = True
            self._cell_buf = []
        elif self._in_cell and t == "br":
            self._cell_buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._cur_row.append("".join(self._cell_buf).strip())
            self._in_cell = False
            self._cell_buf = []
        elif t == "tr" and self._in_row:
            if any(c.strip() for c in self._cur_row):
                self._cur_table.append(self._cur_row)
            self._in_row = False
            self._cur_row = []
        elif t == "table" and self._in_table > 0:
            if self._in_table == 1 and self._cur_table:
                self.tables.append(self._cur_table)
                self._cur_table = []
            self._in_table -= 1

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)


def _decode_text_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _parse_spreadsheetml_sheets(text: str) -> List[Tuple[str, List[List[object]]]]:
    """Parse Excel 2003 XML SpreadsheetML (.xls XML exports) cleanly using stdlib ElementTree."""
    try:
        root = ET.fromstring(text.strip())
    except Exception:
        return []
    sheets: List[Tuple[str, List[List[object]]]] = []
    for ws in root.iter():
        if not ws.tag.lower().endswith("worksheet"):
            continue
        sname = ""
        for k, v in ws.attrib.items():
            if k.lower().endswith("name"):
                sname = v
                break
        rows: List[List[object]] = []
        for row_el in ws.iter():
            if not row_el.tag.lower().endswith("}row") and row_el.tag.lower() != "row":
                continue
            cur_row: List[object] = []
            col_cursor = 0
            for cell_el in row_el:
                if not cell_el.tag.lower().endswith("cell"):
                    continue
                idx_attr = None
                for k, v in cell_el.attrib.items():
                    if k.lower().endswith("index"):
                        try:
                            idx_attr = int(v) - 1
                        except ValueError:
                            idx_attr = None
                        break
                if idx_attr is not None and idx_attr > col_cursor:
                    cur_row.extend([""] * (idx_attr - col_cursor))
                    col_cursor = idx_attr
                cell_text = ""
                for child in cell_el.iter():
                    if child.tag.lower().endswith("data") and child.text:
                        cell_text += child.text
                cur_row.append(cell_text)
                col_cursor += 1
            if any(_clean_text(c) for c in cur_row):
                rows.append(cur_row)
        if rows:
            sheets.append((sname or f"Sheet{len(sheets) + 1}", rows))
    return sheets


def _load_legacy_xls_sheets(path: Path) -> List[Tuple[str, List[List[object]]]]:
    """Read ALL sheets of legacy .xls files via xlrd, built-in BIFF8 reader, HTML/XML/TSV, or Excel COM."""
    # 1. Try xlrd if installed
    try:
        import xlrd  # type: ignore

        wb = xlrd.open_workbook(str(path))
        return [
            (ws.name, [[ws.cell_value(r, c) for c in range(ws.ncols)] for r in range(ws.nrows)])
            for ws in wb.sheets()
        ]
    except ImportError:
        pass
    except Exception:
        pass

    # 2. Check if .xls is OLE2 binary -> use fast built-in zero-dependency BIFF8 reader!
    raw_bytes = path.read_bytes()
    if raw_bytes[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        try:
            sheets = _read_xls_biff8_sheets(path)
            if sheets:
                return sheets
        except Exception:
            pass
    else:
        text = _decode_text_bytes(raw_bytes)
        low_head = text[:1024].lower()
        # 2a) Excel 2003 XML SpreadsheetML (.xls saved as XML)
        if "<?xml" in low_head and ("workbook" in low_head or "spreadsheet" in low_head):
            xml_sheets = _parse_spreadsheetml_sheets(text)
            if xml_sheets:
                return xml_sheets
        # 2b) HTML <table> saved with .xls extension (very common in VN CRM/ERP/KiotViet exports!)
        if "<table" in low_head or "<tr" in low_head or "<html" in low_head:
            parser = _HTMLTableExtractor()
            parser.feed(text)
            if parser.tables:
                return [(f"Table{i + 1}", tbl) for i, tbl in enumerate(parser.tables)]
        # 2c) Tab-delimited text saved with .xls extension
        if "\t" in text:
            return [("Sheet1", [r for r in csv.reader(io.StringIO(text), delimiter="\t")])]

    # 3. Fallback: convert via installed Microsoft Excel COM on Windows
    with tempfile.TemporaryDirectory() as tmp:
        tmp_xlsx = Path(tmp) / "converted.xlsx"
        ps_script = (
            "$excel = New-Object -ComObject Excel.Application; "
            "$excel.Visible = $false; $excel.DisplayAlerts = $false; "
            "try { "
            f"$wb = $excel.Workbooks.Open('{str(path).replace(chr(39), chr(39)*2)}', 0, $true); "
            f"$wb.SaveAs('{str(tmp_xlsx).replace(chr(39), chr(39)*2)}', 51); "
            "$wb.Close($false); "
            "} finally { $excel.Quit() }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=35,
            )
            if proc.returncode == 0 and tmp_xlsx.exists():
                wb = openpyxl.load_workbook(tmp_xlsx, read_only=True, data_only=True)
                try:
                    return [(name, [list(row) for row in wb[name].iter_rows(values_only=True)]) for name in wb.sheetnames]
                finally:
                    wb.close()
        except Exception:
            pass

    raise ValueError(
        "File .xls đời cũ (Excel 97-2003) chưa đọc trực tiếp được. "
        "Hãy mở file bằng Excel rồi chọn 'Save As -> .xlsx' hoặc kiểm tra file có bị đặt mật khẩu không."
    )


def _load_legacy_xls_rows(path: Path) -> List[List[object]]:
    """Backward-compatible helper returning rows of the first non-empty sheet of an .xls file."""
    sheets = _load_legacy_xls_sheets(path)
    for _, rows in sheets:
        if rows:
            return rows
    return []


def load_customer_file(
    file_path: str | Path,
    default_salutation: str = "Anh/Chị",
    deduplicate: bool = True,
) -> Tuple[List[CustomerRecord], int]:
    """Load customer data from .xlsx, .xlsm, .xls (all sheets!), .csv, or .txt."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file: {path}")

    ext = path.suffix.lower()
    if ext == ".xls":
        sheets = _load_legacy_xls_sheets(path)
        return parse_workbook_sheets(sheets, default_salutation=default_salutation, deduplicate=deduplicate)

    if ext in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = [
                (sname, [list(row) for row in wb[sname].iter_rows(values_only=True)])
                for sname in wb.sheetnames
            ]
        finally:
            wb.close()
        return parse_workbook_sheets(sheets, default_salutation=default_salutation, deduplicate=deduplicate)

    if ext in (".csv", ".tsv", ".txt"):
        content = _decode_text_bytes(path.read_bytes())

        if ext == ".txt":
            return parse_pasted_text(content, default_salutation=default_salutation, deduplicate=deduplicate)

        # CSV / TSV
        sample = "\n".join(content.splitlines()[:10])
        delimiter = "\t" if ext == ".tsv" else ","
        if ext == ".csv":
            for cand in (";", "\t", "|", ","):
                if sample.count(cand) > sample.count(delimiter):
                    delimiter = cand
        reader = csv.reader(io.StringIO(content), delimiter=delimiter)
        rows = [r for r in reader]
        return parse_rows(rows, default_salutation=default_salutation, deduplicate=deduplicate)

    raise ValueError(f"Định dạng file chưa hỗ trợ: {ext} (Hãy dùng .xlsx, .xls, .csv hoặc .txt)")


@dataclass
class MultiFileLoadResult:
    records: List[CustomerRecord] = field(default_factory=list)
    total_duplicates: int = 0
    loaded_files: List[Tuple[str, int, int]] = field(default_factory=list)  # (filename, total_rows, valid_rows)
    empty_files: List[str] = field(default_factory=list)
    failed_files: List[Tuple[str, str]] = field(default_factory=list)  # (filename, error_message)
    skipped_lock_files: List[str] = field(default_factory=list)
    source_paths: List[str] = field(default_factory=list)

    @property
    def source_label(self) -> str:
        names = [fname for fname, _, _ in self.loaded_files]
        if not names:
            return ""
        if len(names) == 1:
            return names[0]
        if len(names) <= 2:
            return f"{len(names)} file: {', '.join(names)}"
        return f"{len(names)} file: {names[0]}, {names[1]} (+{len(names) - 2})"


def expand_input_data_paths(raw_paths: Iterable[str | Path]) -> Tuple[List[Path], List[str]]:
    """Expand mixed file & folder paths into deduplicated supported data files, auto-skipping Excel '~$' lock files."""
    files: List[Path] = []
    skipped_locks: List[str] = []
    seen = set()

    def _add_file(p: Path) -> None:
        if p.name.startswith("~$"):
            skipped_locks.append(p.name)
            return
        if p.suffix.lower() not in SUPPORTED_DATA_EXTENSIONS:
            return
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key not in seen:
            seen.add(key)
            files.append(p)

    for raw in raw_paths:
        if not raw:
            continue
        p = Path(raw)
        try:
            if p.is_dir():
                for child in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                    if child.is_file():
                        _add_file(child)
            elif p.is_file():
                _add_file(p)
        except OSError:
            continue
    return files, skipped_locks


def _enrich_duplicate_record(existing: CustomerRecord, incoming: CustomerRecord) -> None:
    """When two files contain the same valid VN phone, fill any missing Name/Gender/Unit/ZaloName on existing record."""
    if not existing.full_name and incoming.full_name:
        existing.full_name = incoming.full_name
        existing.first_name = incoming.first_name
        existing.raw_name = incoming.raw_name or incoming.full_name
    if not existing.gender and incoming.gender:
        existing.gender = incoming.gender
        if existing.salutation in ("", "Anh/Chị"):
            existing.salutation = incoming.salutation
    elif existing.salutation in ("", "Anh/Chị") and incoming.salutation not in ("", "Anh/Chị"):
        existing.salutation = incoming.salutation
    if not existing.zalo_name and incoming.zalo_name:
        existing.zalo_name = incoming.zalo_name
    if not existing.unit_code and incoming.unit_code:
        existing.unit_code = incoming.unit_code
    if not existing.note and incoming.note:
        existing.note = incoming.note


def merge_customer_lists(
    existing: List[CustomerRecord],
    incoming: List[CustomerRecord],
    deduplicate: bool = True,
) -> Tuple[List[CustomerRecord], int, int]:
    """Merge incoming records onto existing list cleanly without disturbing existing row indices!

    Returns (merged_records, added_count, cross_duplicates).
    """
    merged = list(existing)
    by_phone: Dict[str, CustomerRecord] = {}
    for rec in merged:
        if rec.is_valid and rec.phone and rec.phone not in by_phone:
            by_phone[rec.phone] = rec

    added = 0
    dups = 0
    for rec in incoming:
        if deduplicate and rec.is_valid and rec.phone in by_phone:
            _enrich_duplicate_record(by_phone[rec.phone], rec)
            dups += 1
            continue
        if rec.is_valid and rec.phone:
            by_phone[rec.phone] = rec
        merged.append(rec)
        added += 1
    return merged, added, dups


def load_customer_files(
    file_paths: Iterable[str | Path],
    default_salutation: str = "Anh/Chị",
    deduplicate: bool = True,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> MultiFileLoadResult:
    """Load and merge ANY number of Excel/CSV/TXT files (drag-selected or dropped) in one fast pass.

    - Auto-skips temporary Excel lock files ('~$*.xlsx').
    - Tolerates individual corrupted/empty files while cleanly loading all remaining files.
    - Deduplicates valid VN phones across all files and enriches missing Name/Gender/Mã căn automatically.
    """
    expanded, skipped_locks = expand_input_data_paths(file_paths)
    res = MultiFileLoadResult(skipped_lock_files=skipped_locks)

    # Also record explicitly passed unsupported paths? Only if raw list had non-existent files
    if not expanded:
        return res

    total = len(expanded)
    by_phone: Dict[str, CustomerRecord] = {}

    for idx, fpath in enumerate(expanded, start=1):
        if cancel_check and cancel_check():
            break
        if progress_cb:
            progress_cb(idx, total, fpath.name)
        try:
            file_recs, file_dups = load_customer_file(
                fpath,
                default_salutation=default_salutation,
                deduplicate=deduplicate,
            )
        except Exception as exc:
            res.failed_files.append((fpath.name, str(exc)))
            continue

        if not file_recs:
            res.empty_files.append(fpath.name)
            continue

        res.total_duplicates += file_dups
        file_valid = sum(1 for r in file_recs if r.is_valid)
        res.loaded_files.append((fpath.name, len(file_recs), file_valid))
        res.source_paths.append(str(fpath))

        for rec in file_recs:
            if deduplicate and rec.is_valid and rec.phone in by_phone:
                _enrich_duplicate_record(by_phone[rec.phone], rec)
                res.total_duplicates += 1
                continue
            if rec.is_valid and rec.phone:
                by_phone[rec.phone] = rec
            res.records.append(rec)

    return res
