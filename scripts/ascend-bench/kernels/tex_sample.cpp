// 微基准 2：三线性采样（软件模拟）
//
// 测量目标：每秒采样次数（samples/s）与等效纹素读取带宽（GB/s）。
// 对标：GPU 固定功能纹理单元。这里**故意用标量 gather 实现**，
//       因为这就是软件管线的真实成本 —— 硬件单元一个周期做完的事，
//       SIMT 上要 8 次 gather + 插值。
//
// 输入：
//   uv  : 每像素 4 个 float（u, v, lodFrac, pad），由主机侧预计算，
//         等价于光栅化器输出的插值属性。用 4 对齐是为了满足 32B 搬运粒度。
//   tex : mip0 (mip0W × mip0H × RGBA fp32) 紧接着 mip1 (半分辨率)。
//
// 一次采样 = mip0 双线性 4 次 gather + mip1 双线性 4 次 gather，共 8 次纹素读取。
//
// 对应主机侧 ACL 直调：
//   tex_sample_kernel<<<blockNum, nullptr, stream>>>(gmOut, gmUv, gmTex,
//                                                    totalPixels, tilePixels, mip0W, mip0H);

#include "bench_common.h"

using namespace AscendC;

constexpr uint32_t kUvStride = 4;

// 单层双线性：给定连续坐标 fx/fy，做 clamp-to-edge 的 4 点击取
__aicore__ inline void SampleBilinear(GlobalTensor<float> tex, uint32_t base, uint32_t w,
                                      uint32_t h, float fx, float fy, float out[kChannels]) {
    // 手写 floor，避免核上依赖 floorf
    int32_t x0 = (int32_t)fx;
    if ((float)x0 > fx) {
        --x0;
    }
    int32_t y0 = (int32_t)fy;
    if ((float)y0 > fy) {
        --y0;
    }
    const float tx = fx - (float)x0;
    const float ty = fy - (float)y0;

    int32_t x1 = x0 + 1;
    int32_t y1 = y0 + 1;

    const int32_t wmax = (int32_t)w - 1;
    const int32_t hmax = (int32_t)h - 1;
    x0 = (x0 < 0) ? 0 : ((x0 > wmax) ? wmax : x0);
    x1 = (x1 < 0) ? 0 : ((x1 > wmax) ? wmax : x1);
    y0 = (y0 < 0) ? 0 : ((y0 > hmax) ? hmax : y0);
    y1 = (y1 < 0) ? 0 : ((y1 > hmax) ? hmax : y1);

    const uint32_t row0 = base + (uint32_t)y0 * w * kChannels;
    const uint32_t row1 = base + (uint32_t)y1 * w * kChannels;
    const uint32_t col0 = (uint32_t)x0 * kChannels;
    const uint32_t col1 = (uint32_t)x1 * kChannels;

    for (uint32_t ch = 0; ch < kChannels; ++ch) {
        const float v00 = tex.GetValue(row0 + col0 + ch);
        const float v10 = tex.GetValue(row0 + col1 + ch);
        const float v01 = tex.GetValue(row1 + col0 + ch);
        const float v11 = tex.GetValue(row1 + col1 + ch);
        const float top = v00 + (v10 - v00) * tx;
        const float bot = v01 + (v11 - v01) * tx;
        out[ch] = top + (bot - top) * ty;
    }
}

extern "C" __global__ __aicore__ void tex_sample_kernel(GM_ADDR out, GM_ADDR uv, GM_ADDR tex,
                                                        uint32_t totalPixels, uint32_t tilePixels,
                                                        uint32_t mip0W, uint32_t mip0H) {
    const uint32_t mip1W = mip0W / 2;
    const uint32_t mip1H = mip0H / 2;
    const uint32_t mip0Elems = mip0W * mip0H * kChannels;
    const bool hasMip1 = (mip1W > 0 && mip1H > 0);

    GlobalTensor<float> outG;
    GlobalTensor<float> uvG;
    GlobalTensor<float> texG;
    outG.SetGlobalBuffer((__gm__ float*)out, totalPixels * kChannels);
    uvG.SetGlobalBuffer((__gm__ float*)uv, totalPixels * kUvStride);
    texG.SetGlobalBuffer((__gm__ float*)tex, mip0Elems + mip1W * mip1H * kChannels);

    uint32_t start = 0;
    uint32_t len = 0;
    CalcBlockRange(totalPixels, start, len);
    if (len == 0 || tilePixels == 0) {
        return;
    }

    TPipe pipe;
    TQue<TPosition::VECIN, 2> queUv;
    TQue<TPosition::VECOUT, 2> queOut;
    pipe.InitBuffer(queUv, 2, tilePixels * kUvStride * sizeof(float));
    pipe.InitBuffer(queOut, 2, tilePixels * kBytesPerPixel);

    for (uint32_t done = 0; done < len; done += tilePixels) {
        const uint32_t n = TileLen(len, done, tilePixels);

        LocalTensor<float> uvTile = queUv.AllocTensor<float>();
        LocalTensor<float> outTile = queOut.AllocTensor<float>();
        DataCopy(uvTile, uvG[(start + done) * kUvStride], n * kUvStride);
        // 搬入后必须等 DMA 完成再读，否则读到未就绪的 UB
        queUv.EnQue(uvTile);
        LocalTensor<float> uvIn = queUv.DeQue<float>();

        for (uint32_t i = 0; i < n; ++i) {
            const float u = uvIn.GetValue(i * kUvStride + 0);
            const float v = uvIn.GetValue(i * kUvStride + 1);
            const float lodFrac = uvIn.GetValue(i * kUvStride + 2);

            float c0[kChannels];
            float c1[kChannels];
            SampleBilinear(texG, 0, mip0W, mip0H, u * (float)mip0W - 0.5f,
                           v * (float)mip0H - 0.5f, c0);
            if (hasMip1) {
                SampleBilinear(texG, mip0Elems, mip1W, mip1H, u * (float)mip1W - 0.5f,
                               v * (float)mip1H - 0.5f, c1);
            } else {
                for (uint32_t ch = 0; ch < kChannels; ++ch) {
                    c1[ch] = c0[ch];
                }
            }

            const float inv = 1.0f - lodFrac;
            for (uint32_t ch = 0; ch < kChannels; ++ch) {
                outTile.SetValue(i * kChannels + ch, c0[ch] * inv + c1[ch] * lodFrac);
            }
        }

        queOut.EnQue(outTile);
        LocalTensor<float> outDev = queOut.DeQue<float>();
        DataCopy(outG[(start + done) * kChannels], outDev, n * kChannels);
        queUv.FreeTensor(uvIn);
        queOut.FreeTensor(outDev);
    }
}
