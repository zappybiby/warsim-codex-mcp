"""Generate the 1.3.5 catalog: python tools/build_kingdom_catalog.py path/to/Warsim.exe

Only this offline analysis command needs capstone 5. The MCP server uses the generated JSON.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct

from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86_const import X86_OP_MEM, X86_REG_RIP

ROOT = Path(__file__).resolve().parents[1]
BUILD = "93d159754192876538b175b1a50a515e256806dce9f03e2d7f50a32880686e5f"

# Anchors index printable strings in .rdata for this exact executable. Follow their
# code references to recover pooled labels used in more than one menu.
ANCHORS = {
    "1":402, "1/1":411, "1/1/1":421, "1/1/2":538, "1/1/3":575, "1/1/4":634,
    "1/1/5":664, "1/1/6":780, "1/2":867, "1/3":920, "1/4":962, "1/5":1098,
    "1/6":1312, "1/7":[1327,1332,1339], "1/7/new":1327, "1/7/active":1332, "1/7/paused":1339,
    "2":1352, "2/company":[1448,1465], "2/company/hired":1448, "2/company/available":1465, "2/8":1407, "2/company/targets":1539,
    "3":1765, "3/1":1798, "3/2":1878, "3/3":1928, "3/4":1958, "3/4/14":2024, "3/5":2036,
    "3/champion":[2066,2104], "3/13":66945, "3/11":2125, "3/12":2451,
    "4":2489, "4/1":2533, "4/2":2694, "4/2/peace":2702, "4/3":2801, "4/4":2942,
    "4/5":2974, "4/5/kingdom":[3036,3088,3104], "4/5/kingdom/trade":3118, "4/6":4550, "4/6/1":4559, "4/6/4":4656, "4/7":4721, "4/7/1":4837,
    "4/7/gang":[4906,4953], "4/8":5130, "4/8/group":5161, "4/8/group/4":5228,
    "4/9":5614, "4/11":5767, "4/13":5815, "4/15":6083, "4/16":6100, "4/17":6164,
    "5":6214, "5/1":6230, "5/2":6270, "5/3":6294, "5/4":6334, "5/5":6352,
    "5/6":6381, "5/7":6427, "5/7/1":6434, "5/8":6467, "5/demonic":6543, "5/evil":6558,
    "6":6603, "6/1":6619, "6/2":6859, "6/3":6905, "6/4":6997, "6/5":7012,
    "6/6":7208, "6/7":7258, "6/10":7525, "6/11":7559,
    "7":7683, "7/2":13419, "7/2/1":13438, "7/2/2":13515, "7/2/3":13539, "7/2/4":13552, "7/2/5":13571, "7/3":13806, "7/4":13820, "7/visitor-rules":13880,
    "7/visitor-rules/1":13882, "7/mirror":14229, "7/demonic-advisor":14312, "7/tutorial":13907, "7/tutorial/11":14098, "7/council":66945,
    "8":14415, "8/champion":14574, "8/tournaments":14829, "8/rules":14897,
    "8/upgrades":14951, "8/hall-of-fame":15037,
    "9":15262, "9/5":[15369,15395], "9/6":15410,
    "10":15496, "10/1":17793, "10/1/5":17844, "10/1/6":17815, "10/2":16338, "10/3":17296,
    "10/4":17532, "10/5":[17593,17604,17628], "10/6":[17646,17649], "10/7":15744,
    "10/8":15699, "10/9":17873, "10/10":15571, "10/11":15550,
    "11":17917, "11/7":17934, "11/4":125, "11/3":60779, "11/3/1":60783, "11/8":58890,
}
ROOT_MENUS = ("Recruit, Sell, and Disband Troops", "Hire Mercenary Companies",
              "Manage Staff and Champions", "Arrange Diplomacy", "Change Laws of the Land",
              "Kingdom Upgrades", "Visit the Throne Room", "Visit the Arena", "Visit the Royal Bank",
              "Visit Other Buildings", "Kingdom Reports")


def read_image(data):
    pe = struct.unpack_from("<I", data, 60)[0] + 4
    _, count, _, table, size, opt, _ = struct.unpack_from("<HHIIIHH", data, pe)
    sections = []
    for i in range(count):
        off = pe + 20 + opt + 40*i
        sections.append((data[off:off+8].rstrip(b"\0"), *struct.unpack_from("<IIII", data, off+8)))
    symbols = {}
    i = 0
    while i < size:
        off = table + 18*i
        name = data[off:off+8]
        if name[:4] == bytes(4):
            start = table + 18*size + struct.unpack_from("<I", name, 4)[0]
            name = data[start:data.index(b"\0", start)]
        value, section, _, _, aux = struct.unpack_from("<IhHBB", data, off+8)
        if section > 0:
            name = name.rstrip(b"\0").decode("ascii", errors="replace")
            symbols[name] = sections[section-1][2] + value
        i += 1 + aux
    return sections, symbols


def menu_catalog(data, sections, symbols):
    def section(name):
        _, _, base, length, start = next(s for s in sections if s[0] == name)
        return base, data[start:start+length]

    ro_base, ro = section(b".rdata")
    literals = {ro_base+m.start():m.group().decode("ascii") for m in re.finditer(rb"[ -~]{4,}", ro)}
    base, code = section(b".text")
    # Look for direct RIP-relative MOV/LEA operands. Decode candidates to verify
    # the address and operand before assigning a literal to a renderer.
    names = {addr:name for name,addr in symbols.items() if re.fullmatch(r"choice\d*",name)}
    names.update(literals)
    decoder = Cs(CS_ARCH_X86, CS_MODE_64)
    decoder.detail = True
    refs = []
    starts = defaultdict(list)
    for match in re.finditer(rb"(?:[\x48\x4c])?[\x8b\x8d][\x05\x0d\x15\x1d\x25\x2d\x35\x3d]", code):
        end = match.end()+4
        target = base + end + struct.unpack_from("<i",code,match.end())[0]
        if target not in names:
            continue
        ins = next(decoder.disasm(code[match.start():end], base+match.start(), count=1), None)
        if not ins or not any(op.type == X86_OP_MEM and op.mem.base == X86_REG_RIP
                              and ins.address+ins.size+op.mem.disp == target for op in ins.operands):
            continue
        starts[target].append(len(refs))
        refs.append(names[target])
    addresses = list(literals)
    maps = {"":{str(i):[name] for i,name in enumerate(ROOT_MENUS,1)}}
    for path, indices in ANCHORS.items():
        options = defaultdict(list)
        for index in indices if isinstance(indices,list) else [indices]:
            matches = starts[addresses[index]]
            if not matches:
                raise ValueError(f"Missing code reference for menu {path}, anchor {index}")
            start = matches[0]
            for label in refs[start:start+2500]:
                if path == "2/company/hired" and label == literals[addresses[1465]]:
                    break
                if label == "0) Exit" or re.fullmatch(r"choice\d*",label):
                    break
                option = re.fullmatch(r"\s*(\d+)\)\s*(.*)",label)
                if option and "DEBUG:" not in label:
                    key, title = option.groups()
                    title = title.strip() or "(campaign specific)"
                    if title not in options[key]:
                        options[key].append(title)
        maps[path] = dict(options)
    return maps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe",type=Path)
    data = parser.parse_args().exe.read_bytes()
    if hashlib.sha256(data).hexdigest() != BUILD:
        raise SystemExit("Unsupported Warsim executable")
    sections, symbols = read_image(data)
    menus = menu_catalog(data, sections, symbols)
    fields = json.loads((ROOT/"kingdom_fields.json").read_text())
    offsets = {}
    for names in fields.values():
        for name in names.split():
            symbol = name if name in symbols else f"_Z{len(name)}{name}B5cxx11"
            offsets[name] = [symbols[symbol], "int" if symbol == name else "string"]
    result = {"sha256":BUILD, "menus":menus, "fields":offsets}
    (ROOT/"kingdom_catalog.json").write_text(json.dumps(result,ensure_ascii=True,indent=1)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
