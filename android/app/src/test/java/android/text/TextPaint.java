package android.text;

/** Every letter is half as wide as the text is high. */
public class TextPaint {
    private float size;

    public void setTextSize(float size) { this.size = size; }
    public float measureText(String text) { return text.length() * size / 2; }
}
