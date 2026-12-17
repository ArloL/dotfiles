# Ungoogled Chromium Setup

* `chrome://flags`
    * Handling of extension MIME type requests: Always prompt for install
* Settings / `chrome://settings/`
    * Search engine: DuckDuckGo
    * Languages
        * Spell check: English (United States)
    * Downloads
        * Ask where to save each file before downloading: off
        * Show downloads when they're done: off
* Bookmarks Bar context menu
    * Show Bookmark Bar
        * Always Show
        * Show Tab Groups: off
* Close the last tab of a tab group
    * Don't ask again: on

# Chromium Web Store

* Open <https://github.com/NeverDecaf/chromium-web-store/releases/latest>
* Click `Chromium.Web.Store.crx` and confirm the install prompt
* Pin to toolbar

# Claude

* Install from <https://chromewebstore.google.com/detail/fcoeoabgfenejglbffodgkkbkcdhcgfn>
* Pin to toolbar
* Sign in

# uBlock Origin Lite

* Install from <https://chromewebstore.google.com/detail/ddkjiahejlhfcafbddmgiahcphecmpfh>
* Unpin from toolbar
* Settings
    * Restore from file: `chromium/ublock-origin-lite.json`
* Custom filters
    * Paste work filters from Firefox uBlock Origin → My filters
