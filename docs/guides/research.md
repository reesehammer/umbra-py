# Used in research

Independent research has already used Umbra's open archive as an ISR-style
training source, and as the Umbra half of datasets and benchmarks built on
Umbra open data. This page points at that work and at the umbra-py path that
gets you from catalog filters to trainable chips or a scene list —
**discovery → arrays**, not the model.

## ProSR

[ProSR](https://arxiv.org/abs/2609.02377) (Kim & Kim, KAIST-VICLab) curated
about **502 Umbra SLC** acquisitions into roughly **132k patches at 0.25 m** as
an ISR super-resolution benchmark. Code and data notes live at
[KAIST-VICLab/ProSR](https://github.com/KAIST-VICLab/ProSR).

umbra-py does **not** reimplement ProSR or any diffusion / SR model. It covers
the data path those papers need: filtered search, size-aware download, and
chips. ProSR tiled **slant-range** SLC amplitude (not map geometry) —
`sicd_to_amplitude_geotiff` is the matching convert; `sicd_to_geocoded_cog`
warps into ground-range and is a different product. GEC chips are the fast
smoke stand-in, not a ProSR-equivalent training tensor.

## flowt

[flowt-despeckler](https://github.com/W-H-Mitchell/flowt-despeckler)
(Hamish Mitchell, MIT, 2026; MIT License) is a flow-matching despeckler
trained on open Capella and Umbra spotlight and tested on Umbra Panama and
Kourou. It wants a native-grid single-look intensity array (`|SLC|^2`), not
GEC and not a geocoded or multilooked product. umbra-py does not despeckle
and does not wrap flowt. It covers the data path: find and download the
SICD, then a short sarpy snippet writes the float32 `.npy`
([SICD to native-grid intensity](complex-downstream.md#sicd-to-native-grid-intensity-for-flowt-and-similar-models)).
This is a different tensor from the ProSR path on this page, which writes
slant-plane **amplitude** (`sicd_to_amplitude_geotiff` / `umbra convert
--slant-plane`). The open archive has named Melbourne, Panama, and Kourou
SICD campaigns; no scene ids are published, so those stacks are not claimed
to be the training or test set.

## Datasets built on Umbra open data

These are independent datasets whose SAR comes, in whole or in part, from
Umbra's open archive. umbra-py did not build any of them. It is the search
path that lists the Umbra scenes a similar dataset would start from.

### MOVR-SAR

[MOVR-SAR](https://arxiv.org/abs/2611.33673) (Pu, Qi, Shi & Li, 2026) is a
SAR-to-SAR registration benchmark: 450,845 quality-screened tile pairs from
2,774 scene pairs across Capella, Umbra, Sentinel-1, and NISAR. The Umbra
part is 118,581 tile pairs from 1,085 scene pairs of open-data GEC spotlight
imagery, labeled by orbit direction and look side into four categories
(OSLS, ODLD, OSLD, ODLS), with a viewing-angle-separation label. The data is
on Hugging Face as
[PuYuchi/MOVR-SAR](https://huggingface.co/datasets/PuYuchi/MOVR-SAR), and the
GitHub repository [fdhzhz5870/MOVR-SAR](https://github.com/fdhzhz5870/MOVR-SAR)
holds the paper.

umbra-py does not coregister those tiles or reimplement the matching
methods the paper evaluates. GEC is not terrain-corrected, which is why the
authors registered Umbra pairs by image content. What umbra-py does is list
the repeat-pass and opposite-look GEC pairs at a site from metadata:
[Find repeat-pass and opposite-look pairs](../find-repeat-sites.md#find-repeat-pass-and-opposite-look-pairs).

### OpenEarthMap-SAR

[OpenEarthMap-SAR](https://arxiv.org/abs/2501.10891) (Xia, Chen,
Broni-Bediako, Wei, Song & Yokoya) is a land-cover mapping benchmark: 5,033
images over 35 regions in Japan, France, and the USA, Umbra Spotlight SAR
with NAIP / GSI / IGN aerial imagery, 0.15–0.5 m. The data is on
[Zenodo](https://zenodo.org/records/14950559) under CC BY 4.0, with Umbra
credited under CC BY 4.0.

### BRIGHT

[BRIGHT](https://essd.copernicus.org/articles/17/6217/2025/) (Chen et al.,
ESSD 2025) is a multimodal building-damage dataset for all-weather disaster
response: 14 disaster events across 23 regions, very-high-resolution
optical imagery paired with SAR from Capella's and Umbra's open data.
Code: [ChenHongruixuan/BRIGHT](https://github.com/ChenHongruixuan/BRIGHT).

### OpenEarth-OVS44

[OpenEarth-OVS44](https://arxiv.org/abs/2610.29642) (Wei, Chen, Zheng, Liu,
Song, Zhu, Xia & Yokoya, 2026) is an open-vocabulary segmentation benchmark:
290,587 segments from 2,832 RGB images and 1,341 registered RGB-SAR pairs
over 40 cities in France, Japan, and the United States, with a 44-class
taxonomy. The SAR is Umbra Spotlight. The paper says the dataset and code
will be released; as of 2026-11-27 they are not, and the 40 cities are not
named.

umbra-py does not register RGB to SAR; the RGB-SAR alignment is the
authors' manual step. Until scene IDs are published, a live search cannot
reproduce their scene set exactly. For a list of cities or AOIs,
[Reproduce a dataset's Umbra scenes from a city list](../replace-crawler.md#reproduce-a-datasets-umbra-scenes-from-a-city-list)
writes a manifest of the canonical GEC Spotlight scenes over each place,
with the attribution lines.

### UniSAR-7M / DINOSAR

[UniSAR-7M](https://huggingface.co/datasets/YTang/UniSAR-7M) (Tang, Jin,
Miao, Ji, Duan, Zhang & Wang, *International Journal of Digital Earth*,
2026, DOI [10.1080/17538947.2026.2757416](https://doi.org/10.1080/17538947.2026.2757416))
is a 7,047,666-sample SAR pretraining corpus for the DINOSAR
self-supervised model. 1,958,835 samples are Umbra chips cut as
non-overlapping 256×256 tiles from 994 open Umbra scenes (per Figure 2 of
the paper; 2,274 commercial scenes total with Capella and ICEYE).

The dataset card and paper do not publish a scene list. The paper states
that processed tiles and metadata are available from the corresponding
author on request. umbra-py did not build UniSAR-7M and does not
reproduce it. If you hold the tile names and they carry the Umbra
acquisition stem, you can resolve them to scenes with
[Resolve tile names to scenes, and publish a scene manifest](../replace-crawler.md#resolve-tile-names-to-scenes-and-publish-a-scene-manifest).

## How umbra-py helps

- **Index search** with polarization and incidence filters
  (`CatalogIndex.from_release()` / `index.search(...)`) so multi-filter corpus
  assembly does not crawl S3.
- **Download** (`download_item`) after confirming asset size (e.g. HTTP `HEAD` /
  `Content-Length` on the asset `href`).
- **Convert** (`sicd_to_amplitude_geotiff` / `umbra convert --slant-plane`) for
  slant-plane SLC amplitude (the ProSR-like tensor); `sicd_to_geocoded_cog` /
  `umbra convert` when you need that amplitude on a map instead.
- **Chips** (`write_chips` / `umbra chips`) for georeferenced training tiles from
  open GEC — a fast smoke stand-in, not ProSR's slant-range SLC patches.

Walkthrough:
[`examples/09_isr_training_set.ipynb`](https://github.com/reesehammer/umbra-py/blob/main/examples/09_isr_training_set.ipynb)
(search → size-check → chip). Chip mechanics alone:
[`examples/05_detection_chips.ipynb`](https://github.com/reesehammer/umbra-py/blob/main/examples/05_detection_chips.ipynb).

That path is **amplitude**. `umbra convert` / `sicd_to_amplitude_geotiff`
discard phase. For a phase-preserving SICD/CPHD stack (download and stop;
open Umbra SICD is RGAZIM/PFA), see
[Complex products (SICD/CPHD)](complex-downstream.md).

## License & affiliation

Umbra open imagery is **CC BY 4.0**. The copyright notice Umbra requires on
adapted materials is on [Citing](../citing.md). umbra-py also stamps
*"Contains Umbra open data, licensed under CC BY 4.0."* on its outputs.
This is an independent, unofficial toolkit and is **not affiliated with
Umbra Lab, Inc.**
