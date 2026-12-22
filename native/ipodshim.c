/*
 * ipodshim — a small, flat C API over libgpod so the Python UI can drive an
 * iPod through ctypes without mirroring libgpod's (large) struct layouts.
 *
 * Every string handed back to the caller is g_malloc'd and must be released
 * with ip_free(). Errors are reported through ip_last_error().
 */
#include <gpod/itdb.h>
#include <gdk-pixbuf/gdk-pixbuf.h>
#include <glib/gstdio.h>
#include <string.h>
#include <stdint.h>
#include <time.h>

static gchar *last_error = NULL;

static void set_error(const gchar *msg) {
    g_free(last_error);
    last_error = g_strdup(msg ? msg : "unknown error");
}
static void set_gerror(GError *e, const gchar *fallback) {
    set_error(e ? e->message : fallback);
    if (e) g_error_free(e);
}

const char *ip_last_error(void) { return last_error ? last_error : ""; }
void ip_free(void *p) { g_free(p); }

/* ------------------------------------------------------------------ JSON */

static void json_str(GString *s, const gchar *v) {
    if (!v) { g_string_append(s, "null"); return; }
    g_string_append_c(s, '"');
    for (const guchar *p = (const guchar *)v; *p; p++) {
        switch (*p) {
        case '"': g_string_append(s, "\\\""); break;
        case '\\': g_string_append(s, "\\\\"); break;
        case '\n': g_string_append(s, "\\n"); break;
        case '\r': g_string_append(s, "\\r"); break;
        case '\t': g_string_append(s, "\\t"); break;
        default:
            if (*p < 0x20) g_string_append_printf(s, "\\u%04x", *p);
            else g_string_append_c(s, *p);
        }
    }
    g_string_append_c(s, '"');
}
#define JS(key, val) do { g_string_append(s, "\"" key "\":"); json_str(s, (val)); g_string_append_c(s, ','); } while (0)
#define JI(key, val) g_string_append_printf(s, "\"" key "\":%" G_GINT64_FORMAT ",", (gint64)(val))
#define JU(key, val) g_string_append_printf(s, "\"" key "\":\"%" G_GUINT64_FORMAT "\",", (guint64)(val))

static void json_close_obj(GString *s) {
    if (s->len && s->str[s->len - 1] == ',') g_string_truncate(s, s->len - 1);
    g_string_append_c(s, '}');
}

/* ------------------------------------------------------- database handle */

void *ip_open(const char *mountpoint) {
    GError *e = NULL;
    Itdb_iTunesDB *db = itdb_parse(mountpoint, &e);
    if (!db) { set_gerror(e, "could not parse iTunesDB"); return NULL; }
    return db;
}

void ip_close(void *h) { if (h) itdb_free((Itdb_iTunesDB *)h); }

int ip_write(void *h) {
    Itdb_iTunesDB *db = h;
    GError *e = NULL;
    itdb_start_sync(db);
    gboolean ok = itdb_write(db, &e);
    itdb_stop_sync(db);
    if (!ok) { set_gerror(e, "could not write iTunesDB"); return 0; }
    return 1;
}

/* Create a fresh, empty database (keeps SysInfo/SysInfoExtended). */
int ip_init(const char *mountpoint, const char *name) {
    GError *e = NULL;
    if (!itdb_init_ipod(mountpoint, NULL, name, &e)) {
        set_gerror(e, "could not initialise iPod");
        return 0;
    }
    return 1;
}

char *ip_info_json(void *h) {
    Itdb_iTunesDB *db = h;
    GString *s = g_string_new("{");
    const Itdb_IpodInfo *info = itdb_device_get_ipod_info(db->device);
    Itdb_Playlist *mpl = itdb_playlist_mpl(db);
    JS("name", mpl ? mpl->name : NULL);
    JS("mountpoint", itdb_get_mountpoint(db));
    if (info) {
        JS("model_number", info->model_number);
        JS("model", itdb_info_get_ipod_model_name_string(info->ipod_model));
        JS("generation", itdb_info_get_ipod_generation_string(info->ipod_generation));
        g_string_append_printf(s, "\"nominal_capacity_gb\":%g,", info->capacity);
    }
    gchar *v;
    v = itdb_device_get_sysinfo(db->device, "ModelNumStr"); JS("model_num_str", v); g_free(v);
    v = itdb_device_get_sysinfo(db->device, "FirewireGuid"); JS("firewire_guid", v); g_free(v);
    JI("supports_artwork", itdb_device_supports_artwork(db->device));
    JI("supports_video", itdb_device_supports_video(db->device));
    JI("supports_photo", itdb_device_supports_photo(db->device));
    JI("supports_podcast", itdb_device_supports_podcast(db->device));
    JI("supports_chapter_image", itdb_device_supports_chapter_image(db->device));
    JI("track_count", g_list_length(db->tracks));
    json_close_obj(s);
    return g_string_free(s, FALSE);
}

/* ---------------------------------------------------------------- tracks */

static void track_json(GString *s, Itdb_Track *t) {
    g_string_append_c(s, '{');
    JU("dbid", t->dbid);
    JI("id", t->id);
    JS("title", t->title);       JS("artist", t->artist);
    JS("album", t->album);       JS("albumartist", t->albumartist);
    JS("genre", t->genre);       JS("composer", t->composer);
    JS("comment", t->comment);   JS("grouping", t->grouping);
    JS("description", t->description);
    JS("filetype", t->filetype); JS("ipod_path", t->ipod_path);
    JS("tvshow", t->tvshow);     JS("tvepisode", t->tvepisode);
    JS("tvnetwork", t->tvnetwork);
    JS("podcasturl", t->podcasturl); JS("podcastrss", t->podcastrss);
    JS("category", t->category); JS("subtitle", t->subtitle);
    JS("sort_artist", t->sort_artist); JS("sort_album", t->sort_album);
    JS("sort_title", t->sort_title); JS("sort_albumartist", t->sort_albumartist);
    JI("year", t->year);
    JI("track_nr", t->track_nr); JI("tracks", t->tracks);
    JI("cd_nr", t->cd_nr);       JI("cds", t->cds);
    JI("tracklen", t->tracklen); JI("size", t->size);
    JI("bitrate", t->bitrate);   JI("samplerate", t->samplerate);
    JI("rating", t->rating);     JI("playcount", t->playcount);
    JI("skipcount", t->skipcount);
    JI("recent_playcount", t->recent_playcount);
    JI("time_added", t->time_added); JI("time_played", t->time_played);
    JI("time_released", t->time_released);
    JI("bookmark_time", t->bookmark_time);
    JI("mediatype", t->mediatype);
    JI("season_nr", t->season_nr); JI("episode_nr", t->episode_nr);
    JI("compilation", t->compilation);
    JI("has_artwork", itdb_track_has_thumbnails(t));
    JI("movie_flag", t->movie_flag);
    JI("mark_unplayed", t->mark_unplayed);
    JI("bpm", t->BPM);
    JI("explicit", t->explicit_flag);
    json_close_obj(s);
}

char *ip_tracks_json(void *h) {
    Itdb_iTunesDB *db = h;
    GString *s = g_string_new("[");
    for (GList *l = db->tracks; l; l = l->next) {
        track_json(s, l->data);
        if (l->next) g_string_append_c(s, ',');
    }
    g_string_append_c(s, ']');
    return g_string_free(s, FALSE);
}

static Itdb_Track *track_by_dbid(Itdb_iTunesDB *db, guint64 dbid) {
    for (GList *l = db->tracks; l; l = l->next)
        if (((Itdb_Track *)l->data)->dbid == dbid) return l->data;
    set_error("no such track");
    return NULL;
}

/* Field tables so the caller can set fields by name. */
#define STRFIELD(n) { #n, G_STRUCT_OFFSET(Itdb_Track, n) }
static const struct { const char *name; glong off; } str_fields[] = {
    STRFIELD(title), STRFIELD(album), STRFIELD(artist), STRFIELD(genre),
    STRFIELD(filetype), STRFIELD(comment), STRFIELD(category),
    STRFIELD(composer), STRFIELD(grouping), STRFIELD(description),
    STRFIELD(podcasturl), STRFIELD(podcastrss), STRFIELD(subtitle),
    STRFIELD(tvshow), STRFIELD(tvepisode), STRFIELD(tvnetwork),
    STRFIELD(albumartist), STRFIELD(keywords), STRFIELD(sort_artist),
    STRFIELD(sort_title), STRFIELD(sort_album), STRFIELD(sort_albumartist),
    STRFIELD(sort_composer), STRFIELD(sort_tvshow),
};

static int set_str(Itdb_Track *t, const char *field, const char *value) {
    for (gsize i = 0; i < G_N_ELEMENTS(str_fields); i++) {
        if (strcmp(str_fields[i].name, field) == 0) {
            gchar **slot = G_STRUCT_MEMBER_P(t, str_fields[i].off);
            g_free(*slot);
            *slot = (value && *value) ? g_strdup(value) : NULL;
            return 1;
        }
    }
    set_error("unknown string field");
    return 0;
}

static int set_int(Itdb_Track *t, const char *f, gint64 v) {
#define I(n) if (strcmp(f, #n) == 0) { t->n = v; return 1; }
    I(size) I(tracklen) I(cd_nr) I(cds) I(track_nr) I(tracks) I(bitrate)
    I(year) I(volume) I(soundcheck) I(time_added) I(time_modified)
    I(time_played) I(time_released) I(bookmark_time) I(rating) I(playcount)
    I(type1) I(type2) I(compilation) I(starttime) I(stoptime) I(checked)
    I(skipcount) I(skip_when_shuffling) I(remember_playback_position)
    I(flag4) I(lyrics_flag) I(movie_flag) I(mark_unplayed) I(mediatype)
    I(season_nr) I(episode_nr) I(pregap) I(postgap) I(samplecount)
    I(gapless_data) I(gapless_track_flag) I(gapless_album_flag)
    I(explicit_flag) I(visible)
#undef I
    if (strcmp(f, "samplerate") == 0) { t->samplerate = v; t->samplerate2 = v; return 1; }
    if (strcmp(f, "bpm") == 0) { t->BPM = v; return 1; }
    set_error("unknown int field");
    return 0;
}

void *ip_track_new(void) {
    Itdb_Track *t = itdb_track_new();
    t->time_added = t->time_modified = time(NULL);
    t->visible = 1;
    t->mediatype = ITDB_MEDIATYPE_AUDIO;
    /* random, non-zero 64-bit database id */
    do { t->dbid = ((guint64)g_random_int() << 32) | g_random_int(); } while (!t->dbid);
    t->dbid2 = t->dbid;
    return t;
}
void ip_track_discard(void *t) { if (t) itdb_track_free(t); }
int ip_track_set_str(void *t, const char *f, const char *v) { return set_str(t, f, v); }
int ip_track_set_int(void *t, const char *f, int64_t v) { return set_int(t, f, v); }

int ip_track_set_art(void *t, const unsigned char *data, size_t len) {
    if (!len) { itdb_track_remove_thumbnails(t); return 1; }
    if (!itdb_track_set_thumbnails_from_data(t, data, len)) {
        set_error("could not use artwork image");
        return 0;
    }
    return 1;
}

/* Adds a fully populated track to the DB, copies the file and links it into
 * the master playlist (and the Podcasts playlist for podcasts). Ownership of
 * the track passes to the DB. Returns the dbid as a decimal string, or NULL. */
char *ip_track_add(void *h, void *tp, const char *srcfile) {
    Itdb_iTunesDB *db = h;
    Itdb_Track *t = tp;
    GError *e = NULL;
    itdb_track_add(db, t, -1);
    if (!itdb_cp_track_to_ipod(t, srcfile, &e)) {
        set_gerror(e, "copy to iPod failed");
        itdb_track_remove(t);
        return NULL;
    }
    Itdb_Playlist *mpl = itdb_playlist_mpl(db);
    if (mpl) itdb_playlist_add_track(mpl, t, -1);
    if (t->mediatype & ITDB_MEDIATYPE_PODCAST) {
        Itdb_Playlist *pc = itdb_playlist_podcasts(db);
        if (!pc) {
            pc = itdb_playlist_new("Podcasts", FALSE);
            itdb_playlist_set_podcasts(pc);
            itdb_playlist_add(db, pc, -1);
        }
        itdb_playlist_add_track(pc, t, -1);
    }
    return g_strdup_printf("%" G_GUINT64_FORMAT, t->dbid);
}

int ip_track_update_str(void *h, uint64_t dbid, const char *f, const char *v) {
    Itdb_Track *t = track_by_dbid(h, dbid);
    if (!t) return 0;
    t->time_modified = time(NULL);
    return set_str(t, f, v);
}
int ip_track_update_int(void *h, uint64_t dbid, const char *f, int64_t v) {
    Itdb_Track *t = track_by_dbid(h, dbid);
    if (!t) return 0;
    t->time_modified = time(NULL);
    return set_int(t, f, v);
}
int ip_track_update_art(void *h, uint64_t dbid, const unsigned char *d, size_t len) {
    Itdb_Track *t = track_by_dbid(h, dbid);
    return t ? ip_track_set_art(t, d, len) : 0;
}

char *ip_track_filename(void *h, uint64_t dbid) {
    Itdb_Track *t = track_by_dbid(h, dbid);
    return t ? itdb_filename_on_ipod(t) : NULL;
}

int ip_track_remove(void *h, uint64_t dbid, int delete_file) {
    Itdb_iTunesDB *db = h;
    Itdb_Track *t = track_by_dbid(db, dbid);
    if (!t) return 0;
    if (delete_file) {
        gchar *fn = itdb_filename_on_ipod(t);
        if (fn) { g_unlink(fn); g_free(fn); }
    }
    for (GList *l = db->playlists; l; l = l->next)
        while (itdb_playlist_contains_track(l->data, t))
            itdb_playlist_remove_track(l->data, t);
    itdb_track_remove(t);
    return 1;
}

/* Saves the track's artwork (as stored on the iPod) as a PNG. */
int ip_track_art_png(void *h, uint64_t dbid, int size, const char *outpath) {
    Itdb_Track *t = track_by_dbid(h, dbid);
    if (!t) return 0;
    GdkPixbuf *pb = itdb_track_get_thumbnail(t, size, size);
    if (!pb) { set_error("no artwork"); return 0; }
    GError *e = NULL;
    gboolean ok = gdk_pixbuf_save(pb, outpath, "png", &e, NULL);
    g_object_unref(pb);
    if (!ok) { set_gerror(e, "could not save artwork"); return 0; }
    return 1;
}

/* ------------------------------------------------------------- playlists */

char *ip_playlists_json(void *h) {
    Itdb_iTunesDB *db = h;
    GString *s = g_string_new("[");
    for (GList *l = db->playlists; l; l = l->next) {
        Itdb_Playlist *p = l->data;
        g_string_append_c(s, '{');
        JU("id", p->id);
        JS("name", p->name);
        JI("is_mpl", itdb_playlist_is_mpl(p));
        JI("is_podcasts", itdb_playlist_is_podcasts(p));
        JI("is_smart", p->is_spl);
        g_string_append(s, "\"tracks\":[");
        for (GList *m = p->members; m; m = m->next) {
            g_string_append_printf(s, "\"%" G_GUINT64_FORMAT "\"", ((Itdb_Track *)m->data)->dbid);
            if (m->next) g_string_append_c(s, ',');
        }
        g_string_append(s, "]}");
        if (l->next) g_string_append_c(s, ',');
    }
    g_string_append_c(s, ']');
    return g_string_free(s, FALSE);
}

char *ip_playlist_create(void *h, const char *name) {
    Itdb_Playlist *p = itdb_playlist_new(name, FALSE);
    itdb_playlist_add(h, p, -1);
    return g_strdup_printf("%" G_GUINT64_FORMAT, p->id);
}

static Itdb_Playlist *pl_by_id(void *h, guint64 id) {
    Itdb_Playlist *p = itdb_playlist_by_id(h, id);
    if (!p) set_error("no such playlist");
    return p;
}

int ip_playlist_rename(void *h, uint64_t id, const char *name) {
    Itdb_Playlist *p = pl_by_id(h, id);
    if (!p) return 0;
    g_free(p->name);
    p->name = g_strdup(name);
    return 1;
}

int ip_playlist_delete(void *h, uint64_t id) {
    Itdb_Playlist *p = pl_by_id(h, id);
    if (!p) return 0;
    if (itdb_playlist_is_mpl(p)) { set_error("cannot delete the main library"); return 0; }
    itdb_playlist_remove(p);
    return 1;
}

int ip_playlist_add_track(void *h, uint64_t id, uint64_t dbid) {
    Itdb_Playlist *p = pl_by_id(h, id);
    Itdb_Track *t = track_by_dbid(h, dbid);
    if (!p || !t) return 0;
    itdb_playlist_add_track(p, t, -1);
    return 1;
}

int ip_playlist_remove_track(void *h, uint64_t id, uint64_t dbid) {
    Itdb_Playlist *p = pl_by_id(h, id);
    Itdb_Track *t = track_by_dbid(h, dbid);
    if (!p || !t) return 0;
    itdb_playlist_remove_track(p, t);
    return 1;
}

/* Replace the playlist's order with the given list of dbids. */
int ip_playlist_set_order(void *h, uint64_t id, const uint64_t *dbids, int n) {
    Itdb_Playlist *p = pl_by_id(h, id);
    if (!p) return 0;
    GList *members = NULL;
    for (int i = 0; i < n; i++) {
        Itdb_Track *t = track_by_dbid(h, dbids[i]);
        if (t) members = g_list_append(members, t);
    }
    g_list_free(p->members);
    p->members = members;
    p->num = g_list_length(members);
    return 1;
}

/* ---------------------------------------------------------------- photos */

void *ph_open(const char *mountpoint) {
    GError *e = NULL;
    Itdb_PhotoDB *db = itdb_photodb_parse(mountpoint, &e);
    if (e) g_error_free(e);
    if (!db) db = itdb_photodb_create(mountpoint);
    if (!db) set_error("could not open or create the Photo Database");
    return db;
}
void ph_close(void *h) { if (h) itdb_photodb_free(h); }

int ph_write(void *h) {
    GError *e = NULL;
    if (!itdb_photodb_write(h, &e)) { set_gerror(e, "could not write Photo Database"); return 0; }
    return 1;
}

char *ph_json(void *h) {
    Itdb_PhotoDB *db = h;
    GString *s = g_string_new("[");
    for (GList *l = db->photoalbums; l; l = l->next) {
        Itdb_PhotoAlbum *a = l->data;
        g_string_append_c(s, '{');
        JS("name", a->name);
        JI("album_type", a->album_type);
        g_string_append(s, "\"photos\":[");
        for (GList *m = a->members; m; m = m->next) {
            Itdb_Artwork *aw = m->data;
            g_string_append_printf(s, "{\"id\":%u,\"created\":%" G_GINT64_FORMAT "}", aw->id, (gint64)aw->creation_date);
            if (m->next) g_string_append_c(s, ',');
        }
        g_string_append(s, "]}");
        if (l->next) g_string_append_c(s, ',');
    }
    g_string_append_c(s, ']');
    return g_string_free(s, FALSE);
}

int ph_add(void *h, const char *album, const char *file) {
    Itdb_PhotoDB *db = h;
    GError *e = NULL;
    Itdb_Artwork *aw = itdb_photodb_add_photo(db, file, -1, 0, &e);
    if (!aw) { set_gerror(e, "could not add photo"); return 0; }
    if (album && *album) {
        Itdb_PhotoAlbum *a = itdb_photodb_photoalbum_by_name(db, album);
        if (!a) a = itdb_photodb_photoalbum_create(db, album, -1);
        itdb_photodb_photoalbum_add_photo(db, a, aw, -1);
    }
    return 1;
}

static Itdb_Artwork *photo_by_id(Itdb_PhotoDB *db, guint32 id) {
    for (GList *l = db->photos; l; l = l->next)
        if (((Itdb_Artwork *)l->data)->id == id) return l->data;
    set_error("no such photo");
    return NULL;
}

/* album == NULL removes the photo from the iPod entirely. */
int ph_remove(void *h, const char *album, uint32_t id) {
    Itdb_PhotoDB *db = h;
    Itdb_Artwork *aw = photo_by_id(db, id);
    if (!aw) return 0;
    Itdb_PhotoAlbum *a = album ? itdb_photodb_photoalbum_by_name(db, (gchar *)album) : NULL;
    itdb_photodb_remove_photo(db, a, aw);
    return 1;
}

int ph_album_delete(void *h, const char *album, int remove_photos) {
    Itdb_PhotoDB *db = h;
    Itdb_PhotoAlbum *a = itdb_photodb_photoalbum_by_name(db, (gchar *)album);
    if (!a) { set_error("no such album"); return 0; }
    itdb_photodb_photoalbum_remove(db, a, remove_photos);
    return 1;
}

int ph_photo_png(void *h, uint32_t id, int w, int ht, const char *outpath) {
    Itdb_PhotoDB *db = h;
    Itdb_Artwork *aw = photo_by_id(db, id);
    if (!aw) return 0;
    GdkPixbuf *pb = itdb_thumb_to_pixbuf_at_size(db->device, aw->thumbnail, w, ht);
    if (!pb) { set_error("no thumbnail"); return 0; }
    GError *e = NULL;
    gboolean ok = gdk_pixbuf_save(pb, outpath, "png", &e, NULL);
    g_object_unref(pb);
    if (!ok) { set_gerror(e, "could not save"); return 0; }
    return 1;
}
