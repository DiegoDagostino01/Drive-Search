//! File-type groups offered by the desktop app's "File types" filter.
//! The CAD group lists base types; the scanner also accepts their numbered
//! versions (`bracket.prt.3`).
pub const GROUPS: [(&str, &[&str]); 10] = [
    ("Documents", &[
        ".doc", ".docm", ".docx", ".dot", ".dotx", ".log", ".md", ".odt", ".pdf", ".rtf", ".txt", ".wbk", ".wpd", ".wps", ".xps",
    ]),
    ("Spreadsheets", &[
        ".csv", ".ods", ".tsv", ".xlk", ".xls", ".xlsb", ".xlsm", ".xlsx", ".xlt", ".xltm", ".xltx",
    ]),
    ("Presentations", &[".odp", ".pot", ".potx", ".pps", ".ppsx", ".ppt", ".pptm", ".pptx"]),
    ("Emails", &[".eml", ".emlx", ".mbox", ".msg", ".ost", ".pst"]),
    ("CAD and 3D models", &[
        ".3dm", ".3dxml", ".3ds", ".3mf", ".asm", ".cat", ".catdrawing", ".catpart", ".catproduct", ".catscript", ".cgr",
        ".dft", ".dlv", ".drw", ".dtl", ".exp", ".frm", ".gph", ".iam", ".idw", ".ifc", ".iges", ".igs", ".ipn", ".ipt",
        ".jt", ".lay", ".mfg", ".model", ".neu", ".obj", ".off", ".par", ".ply", ".prt", ".psm", ".sab", ".sat", ".sec",
        ".session", ".sldasm", ".slddrw", ".sldlfp", ".sldprt", ".step", ".stl", ".stp", ".stpz", ".wrl", ".x_b", ".x_t",
        ".xas", ".xmt_txt", ".xpr",
    ]),
    ("Drawings", &[".cdw", ".dgn", ".dwf", ".dwfx", ".dwg", ".dwl", ".dwl2", ".dxf"]),
    ("Images", &[
        ".bmp", ".emf", ".gif", ".heic", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".tif", ".tiff", ".webp", ".wmf",
    ]),
    ("Project and notes", &[
        ".mpd", ".mpp", ".mpx", ".one", ".onepkg", ".onetoc2", ".pub", ".vsd", ".vsdm", ".vsdx", ".vssx",
    ]),
    ("Data and analysis", &[
        ".accdb", ".cas", ".cfg", ".dat", ".db", ".ini", ".jou", ".json", ".m", ".mat", ".mcd", ".mcdx", ".mdb", ".msh",
        ".out", ".trn", ".xmcd", ".xmcdz", ".xml", ".yaml", ".yml",
    ]),
    ("Archives", &[".7z", ".cab", ".gz", ".iso", ".rar", ".tar", ".tgz", ".zip"]),
];
