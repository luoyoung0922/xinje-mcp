"""Conservative decoding for XDPPro 3.8.0b grids. Unknown topology returns None."""

from logic import CONTACTS, COMPARE_OPS


def rows(s, size):
    result = {}
    for line in s.strip().splitlines():
        n, _, tail = line.partition(":")
        values = tail.rstrip(",").split(",")
        if len(values) % size or not n.isdigit() or int(n) in result:
            raise ValueError("row")
        group = {}
        for i in range(0, len(values), size):
            x = int(values[i])
            if x in group or x < 0 or x > 255:
                raise ValueError("col")
            group[x] = values[i + 1 : i + size]
        result[int(n)] = group
    return result


def decode(nodes):
    try:
        grid = rows(nodes.findtext("CompressLadNodes", ""), 4)
        links = rows(nodes.findtext("CompressLines", ""), 2)
        if set(links) - set(grid):
            return None
        output = []
        skip = set()
        for y, row in sorted(grid.items()):
            if y in skip:
                continue
            xs = sorted(row)
            end = xs[-1]
            if not end or 0 not in xs or row[end][0] != "0":
                return None
            wires = links.get(y, {})
            if (
                set(wires) & set(row)
                or sorted([*wires, *row]) != list(range(end + 1))
                or any(w != ["10"] for w in wires.values())
            ):
                return None
            flags = [(x, row[x][0]) for x in xs if row[x][0] != "0"]
            alt = None
            join = None
            if flags:
                if len(flags) != 2 or flags[0] != (0, "2") or flags[1][1] != "2":
                    return None
                join = flags[1][0]
                branch = grid.get(y + 1, {})
                if set(branch) != {0} or branch[0][0] != "1":
                    return None
                alt = " ".join(branch[0][2].split())
                if alt.split()[0] not in ("OR", "ORI", "ORP", "ORF"):
                    return None
                expected = {i: ["10"] for i in range(1, join)}
                expected[join] = ["1"]
                if links.get(y + 1, {}) != expected:
                    return None
                skip.add(y + 1)
            for x in xs:
                token = " ".join(row[x][2].split())
                op = token.split()[0]
                if x == 0 and not op.startswith("LD"):
                    return None
                if x != end and (op not in CONTACTS | COMPARE_OPS or x and not op.startswith(("AN", "AND"))):
                    return None
                if x == end and op in CONTACTS | COMPARE_OPS:
                    return None
                if x == join:
                    output.append(alt)
                output.append(token)
        return "\n".join(output) or None
    except (ValueError, KeyError, IndexError):
        return None
