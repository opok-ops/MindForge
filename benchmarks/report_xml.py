"""Read bounded local pytest reports without XML document type declarations."""
import xml.etree.ElementTree as ET


class _ReportBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Test reports must not contain a DTD")


def read_report(path):
    limit = 50 * 1024 * 1024
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Test report exceeds 50 MiB")
    return ET.fromstring(data, parser=ET.XMLParser(target=_ReportBuilder()))
