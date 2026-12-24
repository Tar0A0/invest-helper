import sys

from stockmate.web import main

main(int(sys.argv[1]) if len(sys.argv) > 1 else 8000)
