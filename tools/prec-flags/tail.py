"""Alternative to max_hops=inf: at the end, finish the main BFS only (post steps not repeated)."""
def apply(gd, last):
    real_run = gd._TestWalk.run
    def run(self, start, max_hops):
        out = real_run(self, start, max_hops)
        self.__dict__.setdefault("tails", []).append(out)
        return out
    gd._TestWalk.run = run
    real = gd._protocol_reasons
    def protocol(walk, modified):
        tails = walk.__dict__.get("tails", [])
        rest = set().union(*map(set, tails)) if tails else set()
        if rest:
            walk.expanded -= rest
            real_run(walk, rest, 10**6)
        for t in tails:
            t.clear()
        return real(walk, modified)
    gd._protocol_reasons = protocol
