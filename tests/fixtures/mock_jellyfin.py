import sys
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
LOG = open(os.environ.get("MOCK_LOG", os.devnull), "w")
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj, code=200, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        LOG.write("POST %s %s\n" % (self.path, json.dumps(body))); LOG.flush()
        if "/Items/chbad/PlaybackInfo" in self.path: return self.send({"error": "boom"}, 500)
        if "/PlaybackInfo" in self.path:
            return self.send({"MediaSources": [{"Id": "chms", "LiveStreamId": "LS1", "MediaStreams": []}]})
        if self.path == "/Users/AuthenticateByName":
            return self.send({"AccessToken": "tok123", "User": {"Id": "u1"}})
        self.send(b"", 204)
    def do_GET(self):
        LOG.write("GET %s auth=%s\n" % (self.path, "Token=" in self.headers.get("Authorization", ""))); LOG.flush()
        p = self.path
        if "api_key=" in p: return self.send({}, 401)
        if p == "/System/Info/Public": return self.send({"ServerName": "MockTV", "Version": "12.4.0"})
        if p.startswith("/Videos/"): return self.send(b"#EXTM3U\n#EXT-X-STREAM-INF\nmain.m3u8\n", ctype="text/plain")
        if p.startswith("/LiveTv/Channels"):
            return self.send({"Items": [{"Id": "ch1", "Name": "News 24", "Number": "5", "ImageTags": {"Primary": "z"}, "UserData": {"IsFavorite": True}}, {"Id": "ch2", "Name": "Movies: HD", "ImageTags": {}}, {"Id": "ch3", "Name": "7 Sports", "ImageTags": {}}], "TotalRecordCount": 3})
        if p.startswith("/Items/ch1"):
            return self.send({"Id": "ch1", "Name": "News 24"})
        if p.startswith("/UserViews?") or p == "/Users/u1/Views":
            return self.send({"Items": [{"Id": "L1", "Name": "Movies", "CollectionType": "movies"}, {"Id": "L2", "Name": "Shows", "CollectionType": "tvshows"}, {"Id": "L3", "Name": "Music", "CollectionType": "music"}]})
        if p.startswith(("/Users/u1/Items?", "/Items?")):
            if "IncludeItemTypes" not in p and "ParentId=L1" in p: return self.send({"Items": [{"Id": "z", "Name": "x", "Type": "Folder"}], "TotalRecordCount": 1})
            if "ParentId=L1" in p:
                it = [{"Id": "m1aaaaaa", "Name": "Schindler's List", "Type": "Movie", "ProductionYear": 1993, "Overview": "Drama & <history>", "CommunityRating": 8.9, "PremiereDate": "1993-12-15T00:00:00.0000000Z", "Genres": ["Drama", "War", "History"], "ImageTags": {"Primary": "x"}},
                      {"Id": "m2bbbbbb", "Name": "No Poster", "Type": "Movie", "ImageTags": {}}]
            else:
                it = [{"Id": "e1cccccc", "Name": "Pilot", "Type": "Episode", "SeriesName": "Cool Show", "SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": 1, "ImageTags": {"Primary": "y"}},
                      {"Id": "e2dddddd", "Name": "Second", "Type": "Episode", "SeriesName": "Cool Show", "SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": 2, "ImageTags": {}}]
            return self.send({"Items": it, "TotalRecordCount": len(it)})
        if "/Images/Primary" in p: return self.send(b"\xff\xd8fakejpg", ctype="image/jpeg")
        if p.startswith(("/Users/u1/Items/", "/Items/")):
            return self.send({"Id": "m1aaaaaa", "Name": "Schindler's List", "RunTimeTicks": 100000 * 10**7,
                              "UserData": {"PlaybackPositionTicks": 600 * 10**7},
                              "MediaSources": [{"Id": "ms1", "MediaStreams": [{"Type": "Audio", "Index": 1, "Language": "eng"}, {"Type": "Audio", "Index": 2, "Language": "deu"}, {"Type": "Subtitle", "Index": 3, "Language": "eng"}]}]})
        self.send({}, 404)
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
