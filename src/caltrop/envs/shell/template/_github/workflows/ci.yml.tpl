name: ci
on: [push, pull_request]
jobs:
  test:
    runs-on: [self-hosted, linux, build]
    steps:
      - uses: actions/checkout@v4
      - run: python3 -m pip install -q pytest
      - run: python3 -m pytest
