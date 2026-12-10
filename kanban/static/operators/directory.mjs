const groups = [
  ['矩阵乘与投影', /^(?:Matmul|GroupMatmul|LMHead|Lora|Quant\d+N\d+Group\d+)/i],
  ['注意力与位置编码', /^(?:Attention|FlashAttention|GatedDeltaRule|RotaryPosEmb|TransRopeScatterNDUpdate)/i],
  ['归一化与激活', /^(?:(?:Add)?(?:RmsNorm|LayerNorm|Softmax)|GroupNorm|SwiGlu|Gelu|SiLU|Clip)/i],
  ['量化与类型转换', /^(?:StaticQuant|DynQuant|DynDequant|FloatCastInt)/i],
  ['卷积与图像', /^(?:CausalConv|Conv\d+d|PatchEmbed|UpsampleNearest)/i],
  ['索引与采样', /^(?:TopK|Argmax|Sample|ScatterND)/i],
];

const other = '其他';
export const families = [...groups.map(([label]) => label), other];
const collator = new Intl.Collator('en', {numeric: true, sensitivity: 'base'});
const shortName = name => name.replace(/^Ms/i, '');
const searchKey = name => name.toLowerCase().replace(/[\s_-]+/g, '');

export function familyOf(name) {
  return groups.find(([, pattern]) => pattern.test(shortName(name)))?.[0] ?? other;
}

// Older catalogs contain just the archive paths. New imports include the same counts in the index.
function countArchivedRuns(archives) {
  const ids = new Set();
  let records = 0, rounds = 0, samples = 0;
  for (const archive of archives) {
    for (const item of archive.cases ?? []) {
      let measuredRounds = 0;
      for (const run of item.runs ?? []) {
        const valid = (run.hot ?? []).filter(sample => Array.isArray(sample) && sample.length === 3 &&
          sample.slice(1).some(value => Number.isFinite(value) && value > 0));
        if (valid.length) {
          samples += valid.length;
          measuredRounds++;
        }
      }
      if (measuredRounds) {
        ids.add(item.id);
        records++;
        rounds += measuredRounds;
      }
    }
  }
  return {specs: ids.size, records, rounds, samples};
}

export async function platformCounts(catalog, platform, loadRecord) {
  const counts = {};
  for (const [name, platforms] of Object.entries(catalog.operators)) {
    const files = platforms[platform];
    if (!files?.length) continue;
    const stored = catalog.counts?.[name]?.[platform];
    counts[name] = stored ?? countArchivedRuns(await Promise.all(files.map(loadRecord)));
  }
  return counts;
}

export function countLabel(count) {
  return count?.specs ? count.specs + ' 个规格' : '暂无实测';
}

export function filterOperators(catalogOperators, {family = '', query = '', counts = {}, onlyMeasured = false, sort = 'asc'} = {}) {
  const needle = searchKey(query);
  const matches = [];
  for (const name of Object.keys(catalogOperators)) {
    const category = familyOf(name);
    if (family && family !== category) continue;
    if (needle && !searchKey(name).includes(needle) && !category.includes(needle)) continue;
    const specs = counts[name]?.specs ?? 0;
    if (!onlyMeasured || specs > 0) matches.push({name, specs});
  }

  matches.sort((a, b) => {
    if (sort === 'specs' && a.specs !== b.specs) return b.specs - a.specs;
    const byName = collator.compare(shortName(a.name), shortName(b.name)) || collator.compare(a.name, b.name);
    return sort === 'desc' ? -byName : byName;
  });
  return matches.map(({name}) => name);
}
