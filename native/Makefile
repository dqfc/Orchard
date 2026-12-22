# Builds the C layer Orchard talks to, with libgpod 0.8.3 compiled in.
# Works on Linux, macOS (Homebrew or conda-forge) and Windows (MSYS2 UCRT64).
UNAME := $(shell uname -s)
ifneq (,$(findstring MINGW,$(UNAME))$(findstring MSYS,$(UNAME)))
  LIB = ipodshim.dll
  LDEXTRA = -Wl,--no-undefined
else ifeq ($(UNAME),Darwin)
  LIB = libipodshim.dylib
  LDEXTRA = -Wl,-undefined,error
else
  LIB = libipodshim.so
  LDEXTRA = -Wl,--no-undefined
endif
CFLAGS ?= -O2
PKGS = glib-2.0 gobject-2.0 gmodule-2.0 gdk-pixbuf-2.0 libxml-2.0 zlib
GPOD_SRC = $(filter-out libgpod/gpod/db-artwork-debug.c libgpod/gpod/itdb_sqlite.c,$(wildcard libgpod/gpod/*.c)) \
	libgpod/no_sqlite.c
GPOD_CFLAGS = -DHAVE_CONFIG_H -Ilibgpod -Ilibgpod/gpod -w

all: $(LIB)

$(LIB): ipodshim.c $(GPOD_SRC) libgpod/config.h
	$(CC) $(CFLAGS) -fPIC -shared -o $@ ipodshim.c $(GPOD_SRC) $(GPOD_CFLAGS) \
		$$(pkg-config --cflags --libs $(PKGS)) -lm $(LDEXTRA)

print-lib:
	@echo $(LIB)

.PHONY: all print-lib
