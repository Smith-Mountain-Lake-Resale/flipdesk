"""Writes a go-winres winres.json (icon, version info, manifest) for one program."""
import json, sys
out, name, desc, version, level = sys.argv[1:6]
v4 = ".".join((version.split(".") + ["0", "0", "0"])[:4])
icons = [f"../build/icons/icon-{s}.png" for s in (256, 64, 48, 32, 24, 16)]
doc = {
  "RT_GROUP_ICON": {"#1": {"0000": icons}},
  "RT_MANIFEST": {"#1": {"0409": {
    "identity": {"name": "SmithMountainLakeResale." + name.replace(" ", ""), "version": v4},
    "description": desc, "minimum-os": "win10", "execution-level": level,
    "dpi-awareness": "per monitor v2", "use-common-controls-v6": True, "long-path-aware": True}}},
  "RT_VERSION": {"#1": {"0000": {"fixed": {"file_version": v4, "product_version": v4}, "info": {"0409": {
    "CompanyName": "Smith Mountain Lake Resale", "FileDescription": desc, "ProductName": name,
    "FileVersion": version, "ProductVersion": version, "LegalCopyright": "MIT License — FlipDesk contributors",
    "OriginalFilename": ""}}}}},
}
json.dump(doc, open(out, "w"), indent=1)
