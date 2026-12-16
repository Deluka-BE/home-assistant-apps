"""Pure Takeout interest computation, executed without access to provider state."""
import json
import re
import sys
from collections import Counter
from datetime import datetime

DISCLOSURE = "Lokaal berekend uit uw Takeout/keuzes; geen YouTube API-metriek"


def compute(events, preferences, now, days, kind):
    cutoff = now - days * 86400 if days is not None else None
    terms, channels, videos, history = Counter(), Counter(), Counter(), []
    warnings = Counter()
    for row in events:
        if kind is not None and row["kind"] != kind:
            continue
        if row["timestamp_status"] != "parsed":
            warnings[row["timestamp_status"]] += 1
        if cutoff is not None and (not row["time"] or datetime.fromisoformat(row["time"]).timestamp() < cutoff):
            continue
        history.append(row)
        title = row["title"].casefold()
        terms.update(set(re.findall(r"[^\W\d_][^\W_]{2,39}", title))
                     - {"the", "and", "for", "video", "this", "you", "een", "het", "van", "met", "les", "des"})
        if row["channel_id"] or row["channel"]:
            channels[(row["channel_id"], row["channel"])] += 1
        if row["video_id"]:
            videos[row["video_id"]] += 1
    history.sort(key=lambda row: row["time"] or "", reverse=True)
    return {"disclosure": DISCLOSURE, "provenance": {"field_default": "takeout",
                "preferences": "user_preferences", "disclosure": "local_notice"},
            "sample_count": len(history), "timestamp_warnings": dict(warnings), "terms": [{"term": k, "frequency": v} for k,v in terms.most_common(20)],
            "channels": [{"channel_id": k[0], "title": k[1], "frequency": v} for k,v in channels.most_common(20)],
            "duplicates": [k for k,v in videos.most_common(50) if v > 1],
            "recent_events": history[:25], "preferences": preferences}


if __name__ == "__main__":
    json.dump(compute(**json.load(sys.stdin)), sys.stdout, ensure_ascii=True)
