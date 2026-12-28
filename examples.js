const bloodExamples = [
`pub fn score(stars: i64) -> i64 {
    if stars >= 100 {
        stars + 25
    } else {
        stars
    }
}`,
`pub fn featured(stars: i64) -> bool {
    stars >= 90 && stars < 200
}`,
`priv fn square(n: i64) -> i64 {
    n * n
}

pub fn points(stars: i64) -> i64 {
    square(stars / 10)
}`,
`pub fn sum() -> i64 {
    let i: i64 = 1
    let total: i64 = 0
    while i <= 10 {
        total += i
        i += 1
    }
    total
}`
];
if (typeof module !== 'undefined') module.exports = bloodExamples;
