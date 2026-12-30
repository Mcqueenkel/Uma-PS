use race_exact_rs::math;
#[test]
fn global_native_reference_vectors() {
    let vectors:serde_json::Value=serde_json::from_str(include_str!("math_vectors.json")).unwrap();
    for v in vectors.as_array().unwrap() {
        let x=v["x"].as_f64().unwrap() as f32;
        let actual=if v["function"]=="log10f" {math::log10(x)} else {math::pow(x,v["y"].as_f64().unwrap() as f32)};
        let expected=u32::from_le_bytes(std::array::from_fn(|i|u8::from_str_radix(&v["bits"].as_str().unwrap()[i*2..i*2+2],16).unwrap()));
        assert_eq!(actual.to_bits(),expected,"{v}");
    }
}

/// `square` is the kernel's pow(x, 2) bit for bit, and the kernel leaves x*x rounded only well inside
/// `square`'s margin (1 << 22). SQUARE_STEP=1 checks all 184 million floats of its range (3 s in release).
#[test]
fn square_is_pow_two() {
    let step=std::env::var("SQUARE_STEP").map_or(101,|v|v.parse().unwrap());
    for bits in (0.001f32.to_bits()..4096.0f32.to_bits()).step_by(step) {
        let x=f32::from_bits(bits);let k=math::pow(x,2.0);
        assert_eq!(math::square(x).to_bits(),k.to_bits(),"{x}");
        let p=x as f64*x as f64;
        assert!(p as f32==k || (p.to_bits() & 0x1fff_ffff).abs_diff(1<<28)<1<<19,"{x}");
    }
}
