// What a paste with a file on the clipboard means.
//
// A spreadsheet copies cells as text and as a picture of them, and so do some
// text programs: there the text is what was copied. A picture copied from a
// web page can bring its address along, and a file its name or its place: there
// the file is.

/** The clipboard's text when it is what the person copied, else null. */
export function pastedText(text: string, files: readonly { name: string; type: string }[]): string | null {
  const words = text.trim();
  if (words === "" || !files.every((file) => file.type.startsWith("image/"))) return null;
  const lines = words.split(/\r?\n/).map((line) => line.trim());
  return lines.every((line) => namesFile(line, files)) ? null : text;
}

/** A line that only says where the picture is, or what its file is called. */
function namesFile(line: string, files: readonly { name: string }[]): boolean {
  if (line === "" || /^[a-z][a-z0-9+.-]*:\S+$/i.test(line)) return true;
  if (/^(\/|~\/|\\\\|[a-z]:\\)/i.test(line) && /\.(png|jpe?g|gif|webp|bmp|tiff?|heic|avif|svg)$/i.test(line)) return true;
  return files.some((file) => file.name !== "" && line === file.name);
}
