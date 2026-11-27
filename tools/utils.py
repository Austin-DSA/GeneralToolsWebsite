"""
General utilities
"""
import threading

DATE_TIME_FORMAT = "%Y-%m-%d %H:%M %Z"

class ThreadSafeSet:
    def __init__(self):
        self.items = set()
        self.mutex = threading.Lock()
    
    def hasItem(self, x) -> bool:
        with self.mutex:
            return x in self.items
    
    def addItem(self, x):
        with self.mutex:
            self.items.add(x)
    
    def removeItem(self, x):
        with self.mutex:
            if x in self.items:
                self.items.remove(x)
