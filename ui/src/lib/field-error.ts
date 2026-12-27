// A form field and the words that say why it was refused (TD-5537). The words
// are drawn by FieldError.svelte; these are the attributes that tie the field
// to them, so a screen reader reads them with the field.

export interface RefusedAttrs {
	"aria-invalid"?: "true";
	"aria-describedby"?: string;
}

/** Attributes for a control whose error, if there is one, has the id *id*. */
export function refusedAttrs(id: string, words: string | undefined): RefusedAttrs {
	return words === undefined ? {} : { "aria-invalid": "true", "aria-describedby": id };
}
