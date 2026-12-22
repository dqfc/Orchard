/* Orchard is built without libgpod's SQLite writer (itdb_sqlite.c), which only the iPod
   nano 6G/7G, iPod touch and iPhone need. Those models get a clear error instead. */
#include <config.h>
#include "gpod/itdb_private.h"

int itdb_sqlite_generate_itdbs (FExport *fexp)
{
    g_set_error (&fexp->error, ITDB_FILE_ERROR, ITDB_FILE_ERROR_CORRUPT,
                 "This iPod model needs an SQLite database, which this build of Orchard doesn't write.");
    return -1;
}
