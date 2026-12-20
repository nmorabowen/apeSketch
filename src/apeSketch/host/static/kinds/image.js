/**
 * The "image" kind on the board: a picture placed in a box, its bytes an asset.
 *
 * A raster or a sanitised SVG (spec 1.12). Both are drawn from an <img> loaded
 * from /api/asset/<id>, never put in the page's DOM, so an SVG draws in the
 * browser's secure image mode: no script, no external loads.
 */

import { boxBounds, boxMove, pointInBox } from "./box.js";
import { erasable } from "./structure.js";

function imagesOf(page) {
  return (page && page.images) || {};
}

function transformOp(id, image, pageId) {
  return {
    op: "transform_image",
    image_id: id,
    x: image.x,
    y: image.y,
    width: image.width,
    height: image.height,
    page_id: pageId,
  };
}

function imageSnapshot(image, pageId) {
  const ops = [
    {
      op: "add_image",
      image_id: image.image_id,
      asset_id: image.asset_id,
      page_id: pageId,
      x: image.x,
      y: image.y,
      width: image.width,
      height: image.height,
      author: image.author || "",
      layer: image.layer || "images",
    },
  ];
  if (image.locked) {
    ops.push({ op: "set_image_lock", image_id: image.image_id, locked: true, page_id: pageId });
  }
  return ops;
}

export default {
  name: "image",
  collection: "images",
  idKey: "image_id",
  legacyOrderKey: "image_order",
  v0Rank: 0,
  ink: false,
  box: true,

  /** `b.ensureImageAsset` starts the asset's download; nothing is drawn until it is in. */
  draw(ctx, image, b) {
    if (!image) return;
    const el = b.ensureImageAsset(image.asset_id);
    if (!el || !el.complete || !el.naturalWidth) return;
    ctx.drawImage(el, image.x, image.y, image.width, image.height);
  },

  /** A snapshot arrived: fetch the picture before the first frame needs it. */
  onLoad(image, b) {
    if (image && image.asset_id) b.ensureImageAsset(image.asset_id);
  },

  bounds: boxBounds,
  pickBounds: boxBounds,

  hit(image, x, y) {
    return pointInBox(image, x, y);
  },

  eraseOp(id, pageId) {
    return { op: "erase_image", image_id: id, page_id: pageId };
  },

  transformOp,

  lockOp(id, locked, pageId) {
    return { op: "set_image_lock", image_id: id, locked, page_id: pageId };
  },

  styleOps() {
    return [];
  },

  move: boxMove(transformOp),

  ops: {
    add_image(page, op, b) {
      b.pushZ(page, op.image_id, "image", {
        image_id: op.image_id,
        asset_id: op.asset_id,
        x: op.x,
        y: op.y,
        width: op.width,
        height: op.height,
        author: op.author || "",
        layer: op.layer || "images",
        locked: false,
      });
      b.ensureImageAsset(op.asset_id);
    },
    erase_image(page, op, b) {
      // A locked picture, or one a locked frame holds, refuses the erase (as the host).
      if (!imagesOf(page)[op.image_id] || !erasable(page, op.image_id)) return;
      delete page.images[op.image_id];
      b.dropZ(page, op.image_id);
      b.objectErased("image", op.image_id);
    },
    transform_image(page, op) {
      if (!page.images) page.images = Object.create(null);
      const image = page.images[op.image_id];
      if (image && !image.locked) {
        image.x = op.x;
        image.y = op.y;
        image.width = op.width;
        image.height = op.height;
      }
    },
    set_image_lock(page, op) {
      if (!page.images) page.images = Object.create(null);
      const image = page.images[op.image_id];
      if (image) image.locked = !!op.locked;
    },
    replace_image_source(page, op, b) {
      if (!page.images) page.images = Object.create(null);
      const image = page.images[op.image_id];
      if (image && !image.locked) {
        image.asset_id = op.asset_id;
        b.ensureImageAsset(op.asset_id);
      }
    },
  },

  undo: {
    snapshot: imageSnapshot,
    invert: {
      add_image: (op, page, pageId) => [{ op: "erase_image", image_id: op.image_id, page_id: pageId }],
      erase_image(op, page, pageId) {
        const im = imagesOf(page)[op.image_id];
        return im ? imageSnapshot(im, pageId) : [];
      },
      transform_image(op, page, pageId) {
        const im = imagesOf(page)[op.image_id];
        if (!im || im.locked) return [];
        return [{
          op: "transform_image",
          image_id: op.image_id,
          page_id: pageId,
          x: im.x,
          y: im.y,
          width: im.width,
          height: im.height,
        }];
      },
      set_image_lock(op, page, pageId) {
        const im = imagesOf(page)[op.image_id];
        return im ? [{ op: "set_image_lock", image_id: op.image_id, locked: !!im.locked, page_id: pageId }] : [];
      },
      replace_image_source(op, page, pageId) {
        const im = imagesOf(page)[op.image_id];
        if (!im || im.locked) return [];
        return [{ op: "replace_image_source", image_id: op.image_id, asset_id: im.asset_id, page_id: pageId }];
      },
    },
    applicable: {
      add_image: (op, page) => (imagesOf(page)[op.image_id] ? null : op),
      erase_image: (op, page) => (imagesOf(page)[op.image_id] && erasable(page, op.image_id) ? op : null),
      set_image_lock: (op, page) => (imagesOf(page)[op.image_id] ? op : null),
      transform_image(op, page) {
        const im = imagesOf(page)[op.image_id];
        return im && !im.locked ? op : null;
      },
      replace_image_source(op, page) {
        const im = imagesOf(page)[op.image_id];
        return im && !im.locked ? op : null;
      },
    },
  },
};
