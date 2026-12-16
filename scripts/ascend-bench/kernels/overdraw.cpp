// 微基准 3：overdraw / alpha blend
//
// 测量目标：每秒混合像素数（blends/s），以及等效片上读写流量。
// 对标：GPU 的 ROP 混合单元。软件管线里 blend 要用 3 条向量指令模拟
//       （muls + muls + add），且必须读回目标，这是填满率的主要杀手。
//
// 场景：同一个 tile 上叠 layerCount 层半透明色块，最坏情况（全部重叠）。
//       中间结果留在 UB（等价于 GPU 的 render target 留在 L2），
//       只有最终结果写回 GM —— 这才是 overdraw 的真实成本结构。
//
// 每层颜色取单通道常数（RGBA 同值），保证可以用向量 Duplicate 铺满，
// 不影响 blend 吞吐的测量口径。
//
// 对应主机侧 ACL 直调：
//   overdraw_kernel<<<blockNum, nullptr, stream>>>(gmOut, gmColors, gmAlphas,
//                                                  totalPixels, tilePixels, layerCount);

#include "bench_common.h"

using namespace AscendC;

extern "C" __global__ __aicore__ void overdraw_kernel(GM_ADDR out, GM_ADDR colors, GM_ADDR alphas,
                                                      uint32_t totalPixels, uint32_t tilePixels,
                                                      uint32_t layerCount) {
    GlobalTensor<float> outG;
    GlobalTensor<float> colorG;
    GlobalTensor<float> alphaG;
    outG.SetGlobalBuffer((__gm__ float*)out, totalPixels * kChannels);
    colorG.SetGlobalBuffer((__gm__ float*)colors, layerCount);
    alphaG.SetGlobalBuffer((__gm__ float*)alphas, layerCount);

    uint32_t start = 0;
    uint32_t len = 0;
    CalcBlockRange(totalPixels, start, len);
    if (len == 0 || tilePixels == 0) {
        return;
    }

    TPipe pipe;
    TQue<TPosition::VECCALC, 2> queCal;
    pipe.InitBuffer(queCal, 2, tilePixels * kBytesPerPixel);

    for (uint32_t done = 0; done < len; done += tilePixels) {
        const uint32_t n = TileLen(len, done, tilePixels);
        const int32_t calCount = (int32_t)(n * kChannels);

        LocalTensor<float> acc = queCal.AllocTensor<float>();
        LocalTensor<float> tmp = queCal.AllocTensor<float>();

        Duplicate(acc, 0.0f, calCount);

        for (uint32_t li = 0; li < layerCount; ++li) {
            const float color = colorG.GetValue(li);
            const float alpha = alphaG.GetValue(li);
            const float invAlpha = 1.0f - alpha;

            Duplicate(tmp, color, calCount);
            Muls(tmp, tmp, alpha, calCount);
            Muls(acc, acc, invAlpha, calCount);
            Add(acc, acc, tmp, calCount);
        }

        queCal.EnQue(acc);
        LocalTensor<float> outDev = queCal.DeQue<float>();
        DataCopy(outG[(start + done) * kChannels], outDev, n * kChannels);
        queCal.FreeTensor(outDev);
        queCal.FreeTensor(tmp);
    }
}
