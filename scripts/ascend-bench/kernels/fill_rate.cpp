// 微基准 1：fill rate（固定颜色写 framebuffer）
//
// 测量目标：像素写入吞吐（pixel/s）与等效写带宽（GB/s）。
// 对标：GPU 的 fill rate / glClear，对应软件管线里 ROP 的纯写路径。
//
// 参数 aluIters 用来把 ALU 成本叠上去：
//   aluIters = 0 → 纯写，测带宽上限
//   aluIters > 0 → 每像素多做 aluIters 组向量加减，测 ALU 上限
// 加减成对出现（+1 再 -1），保证结果不变，golden 可以直接比对。
//
// 输出格式：RGBA fp32，16 字节/像素。换算成 RGBA8 的 fill rate 时把带宽除以 4。
//
// 对应主机侧 ACL 直调：
//   fill_rate_kernel<<<blockNum, nullptr, stream>>>(gmOut, color, totalPixels, tilePixels, aluIters);

#include "bench_common.h"

using namespace AscendC;

extern "C" __global__ __aicore__ void fill_rate_kernel(GM_ADDR out, float color,
                                                       uint32_t totalPixels, uint32_t tilePixels,
                                                       uint32_t aluIters) {
    GlobalTensor<float> outG;
    outG.SetGlobalBuffer((__gm__ float*)out, totalPixels * kChannels);

    uint32_t start = 0;
    uint32_t len = 0;
    CalcBlockRange(totalPixels, start, len);
    if (len == 0 || tilePixels == 0) {
        return;
    }

    TPipe pipe;
    TQue<TPosition::VECOUT, 2> queOut;
    pipe.InitBuffer(queOut, 2, tilePixels * kBytesPerPixel);

    for (uint32_t done = 0; done < len; done += tilePixels) {
        const uint32_t n = TileLen(len, done, tilePixels);
        const int32_t calCount = (int32_t)(n * kChannels);

        LocalTensor<float> tile = queOut.AllocTensor<float>();
        Duplicate(tile, color, calCount);

        for (uint32_t i = 0; i < aluIters; ++i) {
            Adds(tile, tile, 1.0f, calCount);
            Adds(tile, tile, -1.0f, calCount);
        }

        // 必须经 EnQue/DeQue 建立"向量计算完成 -> DMA 搬出"的依赖，
        // 否则 UB 写入与 GM 搬运之间没有同步，会出现偶发脏数据（真机复现过）。
        queOut.EnQue(tile);
        LocalTensor<float> outTile = queOut.DeQue<float>();
        DataCopy(outG[(start + done) * kChannels], outTile, n * kChannels);
        queOut.FreeTensor(outTile);
    }
}
