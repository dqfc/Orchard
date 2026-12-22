/* Hand-written config for building libgpod 0.8.3 (with Debian's patches) straight into
   libipodshim, instead of running its autotools build. */
#define GETTEXT_PACKAGE "libgpod"
#define PACKAGE "libgpod"
#define PACKAGE_NAME "libgpod"
#define PACKAGE_VERSION "0.8.3"
#define VERSION "0.8.3"
#define PACKAGE_STRING "libgpod 0.8.3"
#define HAVE_GDKPIXBUF 1
#define HAVE_LIBXML 1
#define HAVE_ZLIB 1
#define HAVE_G_CHECKSUM_RESET 1
#define HAVE_G_INT64_EQUAL 1
#define HAVE_G_INT64_HASH 1
#define HAVE_G_MAPPED_FILE_UNREF 1
#define HAVE_STDINT_H 1
#define HAVE_STDLIB_H 1
#define HAVE_STRING_H 1
#define HAVE_SYS_STAT_H 1
#define HAVE_SYS_TYPES_H 1
#define HAVE_UNISTD_H 1
#ifndef _WIN32
#define HAVE_LOCALTIME_R 1
#define HAVE_STRUCT_TM_TM_GMTOFF 1
#endif
#define LIBGPOD_BLOB_DIR "/usr/lib/libgpod"  /* only used for iPod nano 6G hashing */
