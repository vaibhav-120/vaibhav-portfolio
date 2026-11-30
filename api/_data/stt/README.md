# Speech-to-text model (Moonshine tiny, English)

Used by `api/_lib/stt_lib.py`. These files are shipped with the function so there is no download at runtime.

- `encoder_model.onnx`, `decoder_model_merged.onnx`: the quantized (int8) Moonshine tiny model, from
  `UsefulSensors/moonshine` on Hugging Face, folder `onnx/merged/tiny/quantized`. About 28 MB in total.
- `vocab.json`: the 32,000 token strings, taken from that model's `tokenizer.json`, so text can be decoded
  without the `tokenizers` package.

Moonshine is by Useful Sensors and the English models are released under the MIT licence. Check the
current licence on the model page before redistributing.

If the `.onnx` files are missing, `stt_lib.py` downloads them to `/tmp` on first use.
