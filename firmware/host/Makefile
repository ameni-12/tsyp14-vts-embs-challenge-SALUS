# Host build of the SALUS firmware core: unit tests, the Python vector replay and the two
# board simulators. No ESP32 toolchain needed.
#
#   make test                  build everything and run the C tests
#   make sketch-check          type-check the two Arduino sketches on the host
#   make BUILD=/some/dir ...   build somewhere else (the Python tests do this)

CC ?= cc
BUILD ?= build
PYTHON ?= ../../.venv/bin/python
CORE := ../core
SANITIZE ?= -fsanitize=address,undefined -fno-sanitize-recover=undefined
CFLAGS ?= -O1 -g
ALL_CFLAGS := -std=c99 -D_POSIX_C_SOURCE=200809L -D_DEFAULT_SOURCE -Wall -Wextra -Werror \
	-pedantic -Wshadow -Wconversion -Wstrict-prototypes -Wmissing-prototypes \
	$(CFLAGS) $(SANITIZE) -I$(CORE)

CORE_SRC := $(wildcard $(CORE)/*.c)
PROGRAMS := $(patsubst %.c,$(BUILD)/%,$(wildcard *.c))

all: $(PROGRAMS)

$(BUILD)/%: %.c $(CORE_SRC) $(wildcard $(CORE)/*.h) | $(BUILD)
	$(CC) $(ALL_CFLAGS) -o $@ $< $(CORE_SRC)

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/vectors.txt: ../../tests/firmware/firmware_vectors.py | $(BUILD)
	$(PYTHON) $< > $@

test: all $(BUILD)/vectors.txt
	$(BUILD)/test_vectors $(BUILD)/vectors.txt
	$(BUILD)/test_core

# The two board sketches, checked for syntax and types against stand-ins for the Arduino
# headers (stub/). It does not build firmware: that takes PlatformIO.
CXX ?= c++
SKETCH_CHECK := $(CXX) -std=gnu++17 -fsyntax-only -Wall -Wextra -Werror -Istub -I$(CORE)
sketch-check:
	$(SKETCH_CHECK) ../ecu/src/main.cpp
	$(SKETCH_CHECK) -DSAL_SOFT_AES ../ecu/src/main.cpp
	$(SKETCH_CHECK) ../sensor/src/main.cpp

clean:
	rm -rf $(BUILD)

.PHONY: all test sketch-check clean
