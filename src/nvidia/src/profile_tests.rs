use super::*;

#[test]
fn profiles_are_ordered_and_selectable() {
    assert!(!PROFILES.is_empty());
    for pair in PROFILES.windows(2) {
        assert!(
            pair[0].version < pair[1].version || pair[0].version.len() < pair[1].version.len(),
            "{} before {}",
            pair[0].version,
            pair[1].version
        );
    }
    assert_eq!(request(b"580"), Request::R580);
    assert_eq!(request(b""), Request::R580);
    assert_eq!(request(b"auto\n"), Request::Auto);
    assert_eq!(request(b"615.71.09"), Request::Profile(0));
    assert_eq!(request(b"615"), Request::Profile(0));
    assert_eq!(request(b"61"), Request::Unknown);
    assert_eq!(request(b"999.1.2"), Request::Unknown);
    set_thread_override(Some(None));
    assert!(active().is_none());
    set_thread_override(Some(Some(PROFILES[0])));
    assert_eq!(active().map(|p| p.version), Some("615.71.09"));
    set_thread_override(None);
}

#[test]
fn every_profile_is_consistent() {
    for p in PROFILES {
        assert_eq!(&p.version_z[..p.version.len()], p.version.as_bytes());
        assert_eq!(p.version_z.last(), Some(&0));
        assert_eq!(p.identity.driver_version, p.version.as_bytes());
        assert!(p.firmware.tu10x.gsp.ends_with(b"/gsp_tu10x.bin\0"));
        assert!(p.firmware.tu10x.ucodes.ends_with(b"/ucodes_tu10x.bin\0"));
        assert!(p.firmware.ga10x.gsp.ends_with(b"/gsp_ga10x.bin\0"));
        assert!(p.firmware.ga10x.ucodes.ends_with(b"/ucodes_ga10x.bin\0"));
        if p.version == "620.73.04" {
            assert_eq!(
                p.firmware.gsp_fmc_gb20x,
                b"nvidia/gb202/gsp/fmc-620.73.04.bin\0"
            );
            assert_eq!(
                p.firmware.gsp_bootloader_gb20x,
                b"nvidia/gb202/gsp/bootloader-620.73.04.bin\0"
            );
        } else {
            assert!(p.firmware.gsp_fmc_gb20x.is_empty());
            assert!(p.firmware.gsp_bootloader_gb20x.is_empty());
        }
        // the tables are sorted by (class, id) and the resource list names each class once
        for pair in p.tables.methods.windows(2) {
            assert!((pair[0].class, pair[0].id) < (pair[1].class, pair[1].id));
        }
        for (i, r) in p.tables.resources.iter().enumerate() {
            assert!(p.tables.resources[..i].iter().all(|q| q.class != r.class));
        }
        let l = &p.layout;
        assert!(l.rm.channel_alloc.user_end <= l.rm.channel_alloc.bytes);
        assert!(l.rm.gr_get_info_v2_route < l.rm.gr_get_info_v2_bytes);
        assert!(l.queue.element_size_min <= l.queue.element_size_max);
        assert!(!p.class_db.is_empty());
        assert!(p.uvm.routes.iter().all(|r| r.status + 4 <= r.size));
        assert!(p.major() >= 615, "{}", p.version);
        assert_eq!(p.open_items, 0, "{}", p.version);
    }
}

/// The 615.71.09 profile carries exactly the values the 615 port had as hand-checked constants before the profiles
/// (oracle-checked then by `tools/oracle_gsp_615.py`; now extracted by `tools/gmc_facts.py`).
#[test]
fn the_615_profile_equals_the_former_constants() {
    let p = PROFILES
        .iter()
        .find(|p| p.version == "615.71.09")
        .expect("615.71.09 profile");
    let l = &p.layout;
    assert_eq!(
        (
            l.queue.element_hdr_bytes,
            l.queue.element_size_min,
            l.queue.element_size_max,
            l.queue.header_align,
            l.queue.element_align,
            l.queue.command_queue_bytes,
            l.queue.status_queue_bytes
        ),
        (0x18, 4096, 0x1_0000, 4, 12, 0x4_0000, 0x4_0000)
    );
    let a = &l.rm_args;
    assert_eq!(
        [
            a.bytes,
            a.magic,
            a.size,
            a.flags,
            a.mq_flags,
            a.mq_shared_mem_pa,
            a.mq_cmd_queue_offset,
            a.mq_stat_queue_offset,
            a.mq_element_hdr_size,
            a.mq_element_size_min,
            a.mq_element_size_max,
            a.mq_header_align,
            a.mq_element_align,
            a.mq_pte_count,
            a.sr_init,
            a.gpu_instance,
            a.profiler,
            a.sysmem_heap,
            a.rm_state_monitor,
            a.bindata,
            a.vbios_override
        ],
        [184, 0, 4, 8, 16, 24, 32, 40, 48, 52, 56, 60, 64, 68, 80, 100, 104, 120, 136, 152, 168]
    );
    assert_eq!(
        (
            a.magic_value,
            a.flag_in_pm_transition,
            a.flag_stack_in_dmem,
            a.mq_flag_encryption
        ),
        (0x2050_5347, 1, 2, 1)
    );
    let g = &l.gmc;
    assert_eq!(
        [
            g.max_rpc_size,
            g.gsp_init_max_response,
            g.err_invalid_command_id,
            g.err_request_size_too_large,
            g.err_request_size_too_small,
            g.err_max_response_size_too_small,
            g.err_internal_rm_error
        ],
        [0x10000 - 0x18, 48 * 1024, 0x92, 0x93, 0x94, 0x95, 0x9e]
    );
    let h = &l.hs;
    assert_eq!(
        [
            h.bytes,
            h.imem_phys_addr,
            h.dmem_phys_addr,
            h.ucode_imem_va,
            h.ucode_imem_pa,
            h.ucode_imem_size,
            h.ucode_dmem_va,
            h.ucode_dmem_pa,
            h.ucode_dmem_size,
            h.hs_sig_dmem_addr,
            h.engine_id_mask,
            h.ucode_id,
            h.dmem_va_invalid
        ],
        [80, 0, 8, 32, 36, 40, 44, 48, 52, 56, 60, 64, 0xffff_ffff]
    );
    let r = &l.rm;
    assert_eq!(
        [
            r.kgr_get_info_bytes,
            r.gr_info_index_max_subcontext_count,
            r.device_info_table_bytes,
            r.device_info_entries,
            r.device_info_entry_bytes,
            r.engine_info_type_rm_engine_type,
            r.engine_info_type_runlist,
            r.gr_get_info_v2_bytes,
            r.gr_get_info_v2_route,
            r.gr_info_max_size,
            r.channel_group_alloc_bytes
        ],
        [4032, 0x2c, 3340, 12, 104, 2, 3, 528, 512, 63, 28]
    );
    let c = &r.channel_alloc;
    assert_eq!(
        [
            c.bytes,
            c.user_end,
            c.h_userd_memory,
            c.userd_offset,
            c.engine_type,
            c.cid,
            c.sub_device_id,
            c.instance_mem,
            c.userd_mem,
            c.ramfc_mem,
            c.mthdbuf_mem,
            c.h_phys_channel_group,
            c.internal_flags,
            c.error_notifier_mem,
            c.process_id
        ],
        [
            0x178, 0x98, 0x24, 0x48, 0x88, 0x8c, 0x90, 0x98, 0xb0, 0xc8, 0xe0, 0xf8, 0xfc, 0x100,
            0x130
        ]
    );
    let u = &p.rusd;
    assert_eq!(
        [
            u.shared_data_bytes,
            u.cmd_init,
            u.cmd_set_data_poll,
            u.cmd_get_supported_features,
            u.poll_interval_default_ms,
            u.poll_interval_tesla_ms,
            u.poll_interval_min_ms
        ],
        [3184, 0x2080_0afe, 0x2080_0aff, 0x2080_01ea, 500, 100, 100]
    );
    assert_eq!(p.defaults.imex_channel_count, 2048);
    assert_eq!(p.driver_changelist, 38_888_698);
    assert_eq!(
        p.identity,
        crate::rmapi::abi::Identity {
            driver_version: b"615.71.09",
            driver_version_z: b"615.71.09\0",
            version: b"rel/gpu_drv/r615/r616_69-202",
            version_z: b"rel/gpu_drv/r615/r616_69-202\0",
            branch: b"r616_69",
            title: b"Private r616_69 rel/gpu_drv/r615/r616_69-202 unknown",
            title_z: b"Private r616_69 rel/gpu_drv/r615/r616_69-202 unknown\0",
            changelist: 0,
            official_changelist: 0x0251_64fa,
        }
    );
    assert_eq!(p.firmware.ga10x.gsp, b"nvidia/615.71.09/gsp_ga10x.bin\0");
    assert_eq!(
        p.firmware.ga10x.ucodes,
        b"nvidia/615.71.09/ucodes_ga10x.bin\0"
    );
    assert_eq!(p.firmware.tu10x.gsp, b"nvidia/615.71.09/gsp_tu10x.bin\0");
    assert_eq!(
        p.firmware.tu10x.ucodes,
        b"nvidia/615.71.09/ucodes_tu10x.bin\0"
    );
    let tu = p
        .firmware
        .for_container(crate::gpu::gsp_image::FirmwareContainer::Tu10x);
    assert_eq!(tu.gsp, p.firmware.tu10x.gsp);
    assert!(p.firmware.gsp_fmc_gb20x.is_empty());
    assert!(p.firmware.gsp_bootloader_gb20x.is_empty());
    // Content match: 615 → 580.178.04 set; 620.73/620.85/621.73 → 580.196.07 set (no per-release copy).
    use crate::gpu::gsp_image::GspFwRelease;
    let booters = |v: &str| {
        crate::profile::PROFILES
            .iter()
            .find(|p| p.version == v)
            .unwrap()
            .firmware
            .tu_booters
    };
    assert_eq!(booters("615.71.09"), Some(GspFwRelease::V580_178_04));
    assert_eq!(booters("620.73.04"), Some(GspFwRelease::V580_196_07));
    assert_eq!(booters("620.85.02"), Some(GspFwRelease::V580_196_07));
    assert_eq!(booters("621.73.03"), Some(GspFwRelease::V580_196_07));
}

/// What a Turing boot under the 615 profile loads (ga10x_gsp.rs `init`, `gsprm_load_gmc`): `tu_booters` is
/// `V580_178_04`, so Booters are the bundled 580.178.04 TU102/TU116 ones, and GSP-RM comes from the profile's
/// tu10x container.
#[test]
fn turing_615_boot_uses_bundled_booters_and_tu10x_container() {
    use crate::gpu::gsp_boot::GspFirmwareChipFamily as F;
    use crate::gpu::gsp_image::GspFwRelease;
    use crate::gpu::gsp_ucode as u;
    use crate::gpu::wpr_blob::tests::sha256;
    let p = crate::profile::PROFILES
        .iter()
        .find(|p| p.version == "615.71.09")
        .unwrap();
    assert_eq!(p.firmware.tu_booters, Some(GspFwRelease::V580_178_04));
    assert!(GspFwRelease::from_version_bytes(p.version.as_bytes()).is_none());
    let release = p.firmware.tu_booters.unwrap();
    let (l, unload) = u::booters_for(F::Tu10x, release).unwrap();
    assert_eq!((l, unload), (u::BOOTER_LOAD_TU102, u::BOOTER_UNLOAD_TU102));
    assert_eq!(
        &sha256(l)[..16],
        "7bb181f544a94229",
        "615 must pick 580.178.04 TU102 Load"
    );
    assert_eq!(
        &sha256(unload)[..16],
        "5c7f1aa37d045cc2",
        "615 must pick 580.178.04 TU102 Unload"
    );
    let (l11, u11) = u::booters_for(F::Tu11x, release).unwrap();
    assert_eq!((l11, u11), (u::BOOTER_LOAD_TU116, u::BOOTER_UNLOAD_TU116));
    assert_eq!(p.firmware.tu10x.gsp, b"nvidia/615.71.09/gsp_tu10x.bin\0");
    assert_eq!(
        p.firmware.tu10x.ucodes,
        b"nvidia/615.71.09/ucodes_tu10x.bin\0"
    );
}

/// What a Turing boot under the 620.73.04 profile loads: `tu_booters` is `V580_196_07` (OGKM Booters equal that
/// bundled set; no `ucode/620.73.04/` copy), with GSP-RM from the profile's tu10x container.
#[test]
fn turing_620_73_boot_uses_bundled_booters_and_tu10x_container() {
    use crate::gpu::gsp_boot::GspFirmwareChipFamily as F;
    use crate::gpu::gsp_image::GspFwRelease;
    use crate::gpu::gsp_ucode as u;
    use crate::gpu::wpr_blob::tests::sha256;
    let p = crate::profile::PROFILES
        .iter()
        .find(|p| p.version == "620.73.04")
        .unwrap();
    assert_eq!(p.firmware.tu_booters, Some(GspFwRelease::V580_196_07));
    let release = p.firmware.tu_booters.unwrap();
    let (l, unload) = u::booters_for(F::Tu10x, release).unwrap();
    let (l196, u196) = u::booters_for(F::Tu10x, GspFwRelease::V580_196_07).unwrap();
    assert_eq!((l, unload), (l196, u196));
    assert_eq!(
        &sha256(l)[..16],
        "e82757eb138b502c",
        "620.73.04 must pick 580.196.07 TU102 Load"
    );
    assert_eq!(
        &sha256(unload)[..16],
        "9082a45aab532e1b",
        "620.73.04 must pick 580.196.07 TU102 Unload"
    );
    let (l11, u11) = u::booters_for(F::Tu11x, release).unwrap();
    let (l11_196, u11_196) = u::booters_for(F::Tu11x, GspFwRelease::V580_196_07).unwrap();
    assert_eq!((l11, u11), (l11_196, u11_196));
    assert_eq!(p.firmware.tu10x.gsp, b"nvidia/620.73.04/gsp_tu10x.bin\0");
    assert_eq!(
        p.firmware.tu10x.ucodes,
        b"nvidia/620.73.04/ucodes_tu10x.bin\0"
    );
}

/// A profile whose Turing Booters match no bundled set (`tu_booters: None`) is refused for TU10x/TU11x
/// (same predicate as ga10x_gsp.rs `init` GMCAPI gate). Synthetic: no compiled-in profile has this today.
#[test]
fn turing_refused_when_no_bundled_booters_match() {
    use crate::gpu::gsp_boot::GspFirmwareChipFamily as F;
    use crate::gpu::gsp_image::GspFwRelease;
    // Gate predicate used by ga10x_gsp::init for GMCAPI Turing.
    let admits = |tu_booters: Option<GspFwRelease>, family: F| match family {
        F::Ad10x | F::Gb20x => true,
        F::Tu10x | F::Tu11x => tu_booters.is_some(),
        _ => false,
    };
    assert!(!admits(None, F::Tu10x));
    assert!(!admits(None, F::Tu11x));
    assert!(admits(Some(GspFwRelease::V580_178_04), F::Tu10x));
    assert!(admits(Some(GspFwRelease::V580_196_07), F::Tu11x));
    assert!(admits(None, F::Ad10x));
    assert!(admits(None, F::Gb20x));
    assert!(!admits(None, F::Ga10x));
}

/// Opt-in check of a real GMCAPI Turing container, e.g.
/// `NV_RS_GMC_TU_CONTAINER=/lib/firmware/nvidia/615.71.09/gsp_tu10x.bin` or
/// `/lib/firmware/nvidia/620.73.04/gsp_tu10x.bin`: its `.fwversion` is a profile's release and it carries the TU104
/// signature. Skipped when unset.
#[test]
fn real_gmc_turing_container_has_profile_version_and_tu104_signature() {
    use crate::gpu::gsp_image::GspFirmware;
    let Ok(path) = std::env::var("NV_RS_GMC_TU_CONTAINER") else {
        return;
    };
    let bytes = std::fs::read(&path).expect("read container");
    let fw = GspFirmware::parse(&bytes).expect("parse container");
    assert!(crate::profile::PROFILES
        .iter()
        .any(|p| fw.validate_version(p.version)));
    let tu104 = crate::gpu::chip_arch::profile_for(0x16, 0x4).unwrap();
    assert!(fw
        .signature_for(&tu104, false)
        .is_some_and(|s| !s.is_empty()));
}
