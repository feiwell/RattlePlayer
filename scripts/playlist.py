"""Shared queue policy for the WSL terminal and Windows desktop."""
import random

MODES = ('播完停止', '列表循环', '单曲循环')


class Playlist:
    def __init__(self, paths):
        self.paths = list(paths)
        self.order = list(range(len(paths)))
        self.index = 0
        self.mode = 0
        self.shuffle = False

    @property
    def path(self):
        return self.paths[self.order[self.index]]

    def extend(self, items):
        self.order.extend(range(len(self.paths), len(self.paths) + len(items)))
        self.paths.extend(items)
        if self.shuffle:
            self._reorder()

    def remove(self, row):
        removed = self.order.pop(row)
        self.paths.pop(removed)
        self.order = [n - (n > removed) for n in self.order]
        if row < self.index or self.index == len(self.order):
            self.index = max(0, self.index - 1)

    def toggle_shuffle(self):
        self.shuffle = not self.shuffle
        self._reorder()

    def _reorder(self):
        tail = self.order[self.index + 1:]
        if self.shuffle:
            random.shuffle(tail)
        else:
            tail.sort()
        self.order[self.index + 1:] = tail

    def advance(self, key):
        if key == b'q' or not self.order:
            return False
        if key == b'p':
            self.index = (self.index - 1) % len(self.order)
            return True
        if key is None and self.mode == 2:
            return True
        if self.index + 1 < len(self.order):
            self.index += 1
        elif key is None and self.mode == 0:
            return False
        else:
            if self.shuffle and len(self.order) > 1:
                last = self.order[-1]
                random.shuffle(self.order)
                if self.order[0] == last:
                    self.order[0], self.order[1] = self.order[1], self.order[0]
            else:
                self.order.sort()
            self.index = 0
        return True
