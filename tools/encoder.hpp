#pragma once
struct Encoder {
    HMODULE dll = LoadLibraryExW(L"nvEncodeAPI64.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    NV_ENCODE_API_FUNCTION_LIST api{};
    void* session{};
    NV_ENC_REGISTER_RESOURCE resource{};
    NV_ENC_CREATE_BITSTREAM_BUFFER output{};
    NV_ENC_MAP_INPUT_RESOURCE mapped{};
    NV_ENC_INITIALIZE_PARAMS current{};
    NV_ENC_CONFIG configuration{};
    Encoder() = default;
    Encoder(const Encoder&) = delete;
    ~Encoder() {
        if (session) {
            if (mapped.mappedResource) api.nvEncUnmapInputResource(session, mapped.mappedResource);
            if (output.bitstreamBuffer) api.nvEncDestroyBitstreamBuffer(session, output.bitstreamBuffer);
            if (resource.registeredResource) api.nvEncUnregisterResource(session, resource.registeredResource);
            api.nvEncDestroyEncoder(session);
        }
        if (dll) FreeLibrary(dll);
    }
    template<class Surface>
    void open(Surface& gpu, GUID codec, UINT w, UINT h, UINT rate, UINT fps = 120, bool headers = false) {
        if (!dll) throw std::runtime_error("nvEncodeAPI64 unavailable");
        auto create = reinterpret_cast<decltype(&NvEncodeAPICreateInstance)>(
            GetProcAddress(dll, "NvEncodeAPICreateInstance"));
        if (!create) throw std::runtime_error("No NVENC API");
        api.version = NV_ENCODE_API_FUNCTION_LIST_VER;
        CHECK(create(&api));
        NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS s{};
        s.version = NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS_VER;
        s.deviceType = NV_ENC_DEVICE_TYPE_DIRECTX;
        s.device = gpu.device.Get();
        s.apiVersion = NVENCAPI_VERSION;
        CHECK(api.nvEncOpenEncodeSessionEx(&s, &session));
        NV_ENC_INITIALIZE_PARAMS init{};
        init.version = NV_ENC_INITIALIZE_PARAMS_VER;
        init.encodeGUID = codec;
        init.presetGUID = NV_ENC_PRESET_P1_GUID;
        init.tuningInfo = NV_ENC_TUNING_INFO_ULTRA_LOW_LATENCY;
        init.encodeWidth = init.darWidth = w;
        init.encodeHeight = init.darHeight = h;
        init.frameRateNum = fps; init.frameRateDen = 1;
        init.enablePTD = 1;
        NV_ENC_PRESET_CONFIG preset{};
        preset.version = NV_ENC_PRESET_CONFIG_VER;
        auto& cfg = preset.presetCfg;
        cfg.version = NV_ENC_CONFIG_VER;
        CHECK(api.nvEncGetEncodePresetConfigEx(session, codec, init.presetGUID, init.tuningInfo, &preset));
        cfg.gopLength = fps;
        if (headers) {
            if (codec == NV_ENC_CODEC_H264_GUID) cfg.encodeCodecConfig.h264Config.repeatSPSPPS = 1;
            if (codec == NV_ENC_CODEC_HEVC_GUID) cfg.encodeCodecConfig.hevcConfig.repeatSPSPPS = 1;
            if (codec == NV_ENC_CODEC_AV1_GUID) cfg.encodeCodecConfig.av1Config.repeatSeqHdr = 1;
        }
        cfg.frameIntervalP = 1;
        auto& rc = cfg.rcParams;
        rc.rateControlMode = NV_ENC_PARAMS_RC_CBR;
        rc.averageBitRate = rc.maxBitRate = rate;
        rc.vbvBufferSize = rc.vbvInitialDelay = rate / fps;
        rc.enableLookahead = rc.lookaheadDepth = 0;
        rc.zeroReorderDelay = 1;
        rc.multiPass = NV_ENC_MULTI_PASS_DISABLED;
        init.encodeConfig = &cfg;
        CHECK(api.nvEncInitializeEncoder(session, &init));
        current = init;
        configuration = cfg;
        current.encodeConfig = &configuration;
        resource.version = NV_ENC_REGISTER_RESOURCE_VER;
        resource.resourceType = NV_ENC_INPUT_RESOURCE_TYPE_DIRECTX;
        resource.width = w; resource.height = h;
        resource.resourceToRegister = gpu.texture.Get();
        resource.bufferFormat = NV_ENC_BUFFER_FORMAT_ARGB;
        CHECK(api.nvEncRegisterResource(session, &resource));
        output.version = NV_ENC_CREATE_BITSTREAM_BUFFER_VER;
        CHECK(api.nvEncCreateBitstreamBuffer(session, &output));
    }
    void bitrate(UINT rate) {
        if (rate < 1000000 || rate > 100000000) throw std::invalid_argument("Invalid bitrate");
        NV_ENC_RECONFIGURE_PARAMS change{};
        change.version = NV_ENC_RECONFIGURE_PARAMS_VER;
        change.reInitEncodeParams = current;
        NV_ENC_CONFIG cfg = configuration;
        cfg.rcParams.averageBitRate = cfg.rcParams.maxBitRate = rate;
        cfg.rcParams.vbvBufferSize = cfg.rcParams.vbvInitialDelay = rate / current.frameRateNum;
        change.reInitEncodeParams.encodeConfig = &cfg;
        CHECK(api.nvEncReconfigureEncoder(session, &change));
        configuration = cfg;
    }
    UINT encode(int i, void* dest = nullptr, UINT capacity = 0, bool idr = false) {
        mapped = {};
        mapped.version = NV_ENC_MAP_INPUT_RESOURCE_VER;
        mapped.registeredResource = resource.registeredResource;
        CHECK(api.nvEncMapInputResource(session, &mapped));
        NV_ENC_PIC_PARAMS pic{};
        pic.version = NV_ENC_PIC_PARAMS_VER;
        pic.pictureStruct = NV_ENC_PIC_STRUCT_FRAME;
        pic.inputWidth = resource.width; pic.inputHeight = resource.height;
        pic.bufferFmt = mapped.mappedBufferFmt;
        pic.inputBuffer = mapped.mappedResource;
        pic.outputBitstream = output.bitstreamBuffer;
        pic.inputTimeStamp = i;
        if (idr) pic.encodePicFlags = NV_ENC_PIC_FLAG_FORCEIDR | NV_ENC_PIC_FLAG_OUTPUT_SPSPPS;
        CHECK(api.nvEncEncodePicture(session, &pic));
        NV_ENC_LOCK_BITSTREAM lock{};
        lock.version = NV_ENC_LOCK_BITSTREAM_VER;
        lock.outputBitstream = output.bitstreamBuffer;
        CHECK(api.nvEncLockBitstream(session, &lock));
        if (dest && lock.bitstreamSizeInBytes <= capacity)
            memcpy(dest, lock.bitstreamBufferPtr, lock.bitstreamSizeInBytes);
        CHECK(api.nvEncUnlockBitstream(session, output.bitstreamBuffer));
        CHECK(api.nvEncUnmapInputResource(session, mapped.mappedResource));
        mapped.mappedResource = nullptr;
        if (dest && lock.bitstreamSizeInBytes > capacity) throw std::runtime_error("Insufficient output buffer");
        if (!lock.bitstreamSizeInBytes || lock.pictureType == NV_ENC_PIC_TYPE_B ||
            lock.outputTimeStamp != UINT64(i)) throw std::runtime_error("Invalid output/reordering");
        return lock.bitstreamSizeInBytes;
    }
};
