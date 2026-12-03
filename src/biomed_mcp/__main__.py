"""Allow ``python -m biomed_mcp`` as an alternative to the ``biomed-mcp`` script."""

from biomed_mcp.server import main

if __name__ == "__main__":
    main()
