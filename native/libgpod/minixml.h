/* Orchard: the few libxml2 calls libgpod's plist reader (itdb_plist.c) makes, built on GLib's
 * GMarkup parser instead. This drops libxml2 as a dependency: its library name changes between
 * distributions (libxml2.so.2 vs .so.16), which broke one .deb for every Ubuntu and Debian.
 * Same tree shape as libxml2: elements and text nodes (named "text") linked through
 * children/next; comments, processing instructions and the DOCTYPE are dropped. */
#ifndef ORCHARD_MINIXML_H
#define ORCHARD_MINIXML_H

#include <string.h>
#include <glib.h>

typedef unsigned char xmlChar;

typedef struct _xmlNode {
    xmlChar *name;               /* element name, or "text" */
    gboolean is_text;
    GString *text;               /* text nodes only */
    struct _xmlNode *parent, *children, *last, *next;
} xmlNode;
#define xmlChildrenNode children

typedef struct { xmlNode *root; } xmlDoc;

static xmlNode *minixml_new_child (xmlNode *parent, const char *name, gboolean is_text)
{
    xmlNode *n = g_new0 (xmlNode, 1);
    n->name = (xmlChar *)g_strdup (name);
    n->is_text = is_text;
    n->parent = parent;
    if (is_text)
        n->text = g_string_new (NULL);
    if (parent) {
        if (parent->last)
            parent->last->next = n;
        else
            parent->children = n;
        parent->last = n;
    }
    return n;
}

static void minixml_free_node (xmlNode *n)
{
    while (n) {
        xmlNode *next = n->next;
        minixml_free_node (n->children);
        if (n->text)
            g_string_free (n->text, TRUE);
        g_free (n->name);
        g_free (n);
        n = next;
    }
}

typedef struct { xmlNode *doc_node; xmlNode *cur; } MiniXmlState;

static void minixml_start (G_GNUC_UNUSED GMarkupParseContext *ctx, const gchar *name,
                           G_GNUC_UNUSED const gchar **attr_names, G_GNUC_UNUSED const gchar **attr_values,
                           gpointer user_data, G_GNUC_UNUSED GError **error)
{
    MiniXmlState *st = user_data;
    st->cur = minixml_new_child (st->cur, name, FALSE);
}

static void minixml_end (G_GNUC_UNUSED GMarkupParseContext *ctx, G_GNUC_UNUSED const gchar *name,
                         gpointer user_data, G_GNUC_UNUSED GError **error)
{
    MiniXmlState *st = user_data;
    st->cur = st->cur->parent;
}

static void minixml_text (G_GNUC_UNUSED GMarkupParseContext *ctx, const gchar *text, gsize len,
                          gpointer user_data, G_GNUC_UNUSED GError **error)
{
    MiniXmlState *st = user_data;
    xmlNode *t;
    if (st->cur == st->doc_node)
        return;                  /* whitespace outside the root element */
    t = st->cur->last;
    if (!t || !t->is_text)
        t = minixml_new_child (st->cur, "text", TRUE);
    g_string_append_len (t->text, text, len);
}

static xmlDoc *xmlReadMemory (const char *buffer, int size, G_GNUC_UNUSED const char *url,
                              G_GNUC_UNUSED const char *encoding, G_GNUC_UNUSED int options)
{
    static const GMarkupParser parser = { minixml_start, minixml_end, minixml_text, NULL, NULL };
    MiniXmlState st;
    GMarkupParseContext *ctx;
    gboolean ok;
    xmlDoc *doc;

    st.doc_node = st.cur = minixml_new_child (NULL, "#document", FALSE);
    ctx = g_markup_parse_context_new (&parser, G_MARKUP_TREAT_CDATA_AS_TEXT, &st, NULL);
    ok = g_markup_parse_context_parse (ctx, buffer, size < 0 ? (gssize)strlen (buffer) : size, NULL)
         && g_markup_parse_context_end_parse (ctx, NULL);
    g_markup_parse_context_free (ctx);
    if (!ok || !st.doc_node->children) {
        minixml_free_node (st.doc_node);
        return NULL;
    }
    doc = g_new0 (xmlDoc, 1);
    doc->root = st.doc_node;
    return doc;
}

static xmlDoc *xmlReadFile (const char *filename, const char *encoding, int options)
{
    gchar *data = NULL;
    gsize len = 0;
    xmlDoc *doc;
    if (!g_file_get_contents (filename, &data, &len, NULL))
        return NULL;
    doc = xmlReadMemory (data, (int)len, filename, encoding, options);
    g_free (data);
    return doc;
}

static xmlNode *xmlDocGetRootElement (xmlDoc *doc)
{
    xmlNode *n;
    for (n = doc ? doc->root->children : NULL; n; n = n->next)
        if (!n->is_text)
            return n;
    return NULL;
}

static void xmlFreeDoc (xmlDoc *doc)
{
    if (!doc)
        return;
    minixml_free_node (doc->root);
    g_free (doc);
}

static void minixml_collect (xmlNode *n, GString *out)
{
    for (; n; n = n->next) {
        if (n->is_text)
            g_string_append_len (out, n->text->str, n->text->len);
        else
            minixml_collect (n->children, out);
    }
}

/* Text of a node and everything inside it; free with xmlFree. */
static xmlChar *xmlNodeGetContent (xmlNode *n)
{
    GString *out;
    if (!n)
        return NULL;
    if (n->is_text)
        return (xmlChar *)g_strndup (n->text->str, n->text->len);
    out = g_string_new (NULL);
    minixml_collect (n->children, out);
    return (xmlChar *)g_string_free (out, FALSE);
}

/* A text node holding only whitespace. */
static int xmlIsBlankNode (xmlNode *n)
{
    gsize i;
    if (!n || !n->is_text)
        return 0;
    for (i = 0; i < n->text->len; i++)
        if (!g_ascii_isspace (n->text->str[i]))
            return 0;
    return 1;
}

static int xmlStrcmp (const xmlChar *a, const xmlChar *b)
{
    if (a == b)
        return 0;
    if (!a)
        return -1;
    if (!b)
        return 1;
    return strcmp ((const char *)a, (const char *)b);
}

#define xmlFree g_free

#endif
