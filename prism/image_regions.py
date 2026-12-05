"""Select bounded, source-linked raster crops on a page with native text."""

MAX_REGIONS_PER_PAGE = 6
MAX_REPORTED_REGIONS = 64


def catalog(page):
    left, top, right, bottom = page.cropbox or page.bbox
    width, height = right - left, bottom - top
    if min(width, height) <= 0:
        return {"page_size": [width, height], "regions": [], "unreported_regions": len(page.images)}

    unique = set()
    for image in page.images:
        x0 = max(left, image["x0"])
        y0 = max(top, image["top"])
        x1 = min(right, image["x1"])
        y1 = min(bottom, image["bottom"])
        if x1 > x0 and y1 > y0:
            unique.add(tuple(round(value, 2) for value in (x0 - left, y0 - top, x1 - left, y1 - top)))
    largest = sorted(unique, key=lambda b: (-(b[2] - b[0]) * (b[3] - b[1]), b))
    native = [
        ((c["x0"] + c["x1"]) / 2 - left, (c["top"] + c["bottom"]) / 2 - top)
        for c in page.chars if c["text"].strip()
    ]
    regions = []
    for box in sorted(largest[:MAX_REPORTED_REGIONS], key=lambda b: (b[1], b[0], b)):
        x0, y0, x1, y1 = box
        fraction = (x1 - x0) * (y1 - y0) / (width * height)
        status = "pending"
        if min(x1 - x0, y1 - y0) < 24 or fraction < 0.005:
            status = "small_region"
        elif fraction >= 0.65 and len(native) >= 80:
            inside = sum(x0 <= x <= x1 and y0 <= y <= y1 for x, y in native)
            if inside >= 0.8 * len(native):
                status = "native_text_overlay"
        regions.append({"bounds": list(box), "status": status})

    pending = sorted(
        (region for region in regions if region["status"] == "pending"),
        key=lambda r: (-(r["bounds"][2] - r["bounds"][0]) * (r["bounds"][3] - r["bounds"][1]), r["bounds"]),
    )
    for region in pending[MAX_REGIONS_PER_PAGE:]:
        region["status"] = "region_limit"
    return {"page_size": [width, height], "regions": regions,
            "unreported_regions": max(0, len(largest) - MAX_REPORTED_REGIONS)}
