"""A pretend Notion for the post-link write-back (reels/notion.py write_link): link columns, rows by date,
pages that remember their links, and failures on demand."""
from reels.notion import NotionError

ALL_LINKS = ("Instagram", "YouTube", "TikTok", "LinkedIn", "X", "Pinterest")


class FakeLinkNotion:
    def __init__(self, columns=ALL_LINKS, rows=None, fail=0, page_columns=None):
        self.columns = set(columns)                  # URL columns the database has
        self.page_columns = page_columns             # None = every page has the database's columns
        self.rows = rows                             # (data_source, date) -> [page, ...]; None = one row a date
        self.fail = fail                             # this many update calls raise first
        self.values, self.updates, self.queries, self.reads = {}, [], [], []

    def schema(self, ds):
        return {"Status": {"type": "select"}, **{c: {"type": "url"} for c in self.columns}}

    def rows_on(self, ds, day):
        self.queries.append((ds, day))
        if self.rows is None:
            return [{"id": "row" + day.replace("-", ""), "properties": {}}]
        return self.rows.get((ds, day), [])

    def page(self, pid):
        self.reads.append(pid)
        cols = self.columns if self.page_columns is None else set(self.page_columns)
        return {"properties": {"Status": {"type": "select"},
                               **{c: {"type": "url", "url": self.values.get((pid, c))} for c in cols}}}

    def update(self, pid, props):
        if self.fail:
            self.fail -= 1
            raise NotionError("HTTP 502: bad gateway")
        self.updates.append((pid, props))
        for k, v in props.items():
            self.values[(pid, k)] = v.get("url")

    def link(self, pid, prop):
        return self.values.get((pid, prop))
