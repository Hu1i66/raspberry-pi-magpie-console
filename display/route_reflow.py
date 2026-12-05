"""Match route lanes by request ID and reflow from the currently displayed geometry."""

from typing import NamedTuple

CENTER_X = 154
REFLOW_SECONDS = 0.34


class Graph(NamedTuple):
    hub_y: float
    radius: float
    left: float
    right: float
    style: float


class Lane(NamedTuple):
    entry: tuple
    y: float
    port: float
    opacity: float = 1


def smoothstep(progress):
    progress = max(0, min(1, progress))
    return progress * progress * (3 - 2 * progress)


def targets(entries):
    n = len(entries)
    if n == 1:
        graph = Graph(134, 31, 43, 265, 0)
    elif n <= 3:
        graph = Graph(121, 31, 88, 213, 1)
    else:
        graph = Graph(127, 19, 88, 199, 2)
    pitch = min(43, 119 // max(1, n - 1))
    first = graph.hub_y - pitch * (n - 1) // 2
    lanes = {
        entry[0]["id"]: Lane(entry, first + i*pitch, graph.hub_y + (3*(2*i-n+1))//2)
        for i, entry in enumerate(entries)
    }
    return graph, lanes


class RouteReflow:
    def __init__(self):
        self.target = None
        self.source = None
        self.started = 0
        self.sampled = None

    def update(self, entries, now):
        target = targets(entries)
        if self.target is not None and tuple(target[1]) != tuple(self.target[1]):
            # An interruption starts from the last geometry that was actually drawn.
            self.source = self.sampled
            self.started = now
        self.target = target
        self.sampled, moving = self._sample(now)
        return self.sampled, moving

    def _sample(self, now):
        if self.source is None or now - self.started >= REFLOW_SECONDS:
            self.source = None
            return self.target, False

        old_graph, old_lanes = self.source
        graph, lanes = self.target
        progress = (now - self.started) / REFLOW_SECONDS
        ease = smoothstep(progress)
        enter = smoothstep((progress - .43) / .57)
        leave = 1 - smoothstep(progress / .47)
        current_graph = Graph(*(a + (b-a)*ease for a, b in zip(old_graph, graph)))
        # Paint leaving lanes first, underneath the routes that remain.
        current = {
            key: Lane(lane.entry, lane.y, lane.port, lane.opacity*leave)
            for key, lane in old_lanes.items() if key not in lanes and leave
        }
        for key, goal in lanes.items():
            old = old_lanes.get(key)
            if old is None:
                shift = (1-enter) * (4 if goal.y <= graph.hub_y else -4)
                current[key] = Lane(goal.entry, min(187, goal.y-shift), goal.port, enter)
            else:
                current[key] = Lane(
                    goal.entry,
                    old.y + (goal.y-old.y)*ease,
                    old.port + (goal.port-old.port)*ease,
                    old.opacity + (1-old.opacity)*ease,
                )
        return (current_graph, current), True
