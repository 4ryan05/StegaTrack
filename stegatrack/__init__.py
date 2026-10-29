"""StegaTrack: trace a leaked exam photo back to the center it was printed for.

Pipeline
  prepare  exam PDF + center list -> private exam directory (once per exam)
  embed    exam directory -> one marked PDF per center (words nudged +-2 px)
  trace    exam directory + leaked photo(s) -> center, with a false-alarm figure
"""

__version__ = "0.3.0"
